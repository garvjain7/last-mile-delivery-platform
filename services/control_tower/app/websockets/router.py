"""Authenticated fleet snapshots, WebSocket deltas, and dispatcher rescue requests."""

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, model_validator
from redis.exceptions import RedisError

from services.control_tower.app.config import config
from services.control_tower.app.fleet_state.manager import FleetStateManager
from services.control_tower.app.security import require_http_identity, verify_origin, websocket_identity
from services.control_tower.app.websockets.manager import manager
from streaming.client import add_to_stream, get_redis_client
from streaming.schemas.events import RouteRescueRequestedEvent

logger = logging.getLogger(__name__)
router = APIRouter()
_FLEET_VIEW_ROLES = {"fleet_manager", "dispatcher", "admin"}
_RESCUE_ROLES = {"dispatcher", "admin"}


class RescueRequestBody(BaseModel):
    shift_end: datetime

    @model_validator(mode="after")
    def validate_shift_end(self):
        if self.shift_end.tzinfo is None or self.shift_end <= datetime.now(timezone.utc):
            raise ValueError("A future timezone-aware shift end is required.")
        return self


@router.websocket("/ws/fleet")
async def fleet_websocket_endpoint(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    if not verify_origin(origin):
        await websocket.close(code=4403, reason="Untrusted Origin")
        return
    identity = websocket_identity(websocket, _FLEET_VIEW_ROLES)
    if identity is None:
        await websocket.close(code=4401, reason="Authentication required")
        return

    redis_client = await get_redis_client()
    state = FleetStateManager(redis_client)
    await manager.connect(websocket, lambda: state.snapshot(config.stale_after_seconds))
    try:
        while True:
            remaining = identity.expires_at - int(time.time())
            if remaining <= 0:
                await websocket.close(code=4401, reason="Access token expired")
                return
            try:
                message = await asyncio.wait_for(websocket.receive_text(), timeout=min(25, remaining))
            except asyncio.TimeoutError:
                continue
            if message == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)


@router.post("/rescue/{route_id}", status_code=202)
async def trigger_route_rescue(route_id: uuid.UUID, request: Request, payload: RescueRequestBody) -> JSONResponse:
    identity = require_http_identity(request, _RESCUE_ROLES)
    redis_client = await get_redis_client()
    state = FleetStateManager(redis_client)
    event_id = str(uuid.uuid4())
    lock_state = await state.rescue_lock(str(route_id), event_id)
    if lock_state == -1:
        raise HTTPException(status_code=404, detail="Active route not found.")
    if lock_state == 0:
        raise HTTPException(status_code=409, detail="A rescue request is already in progress.")
    expected_version = int(await redis_client.hget(f"fleet:route:{route_id}", "rescue_base_version") or "0")
    if expected_version < 1:
        await state.release_rescue_lock(str(route_id), event_id)
        raise HTTPException(status_code=409, detail="The active route version is unavailable.")

    event = RouteRescueRequestedEvent(
        event_id=event_id,
        route_id=str(route_id),
        requested_by=identity.user_id,
        expected_version=expected_version,
        shift_end=payload.shift_end.astimezone(timezone.utc).isoformat(),
        requested_at=datetime.now(timezone.utc).isoformat(),
    )
    try:
        await add_to_stream("route_stream", event.model_dump(mode="json"))
    except (RedisError, asyncio.TimeoutError):
        await state.release_rescue_lock(str(route_id), event_id)
        logger.exception("Could not publish rescue request %s", event_id)
        raise HTTPException(status_code=503, detail="Rescue request could not be published.")

    await manager.broadcast({"type": "rescue.requested", "route_id": str(route_id), "event_id": event_id})
    return JSONResponse(status_code=202, content={
        "status": "requested", "route_id": str(route_id), "event_id": event_id,
    })
