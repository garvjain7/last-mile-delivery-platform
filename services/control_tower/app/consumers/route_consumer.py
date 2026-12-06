"""Consume versioned route snapshots and keep only active route state in Redis."""

import logging
import uuid
from collections.abc import Callable

from pydantic import ValidationError
from redis.exceptions import ResponseError

from services.control_tower.app.config import config
from services.control_tower.app.fleet_state.manager import FleetStateManager
from services.control_tower.app.websockets.manager import manager as websocket_manager
from streaming.client import get_redis_client
from streaming.schemas.events import DispatchOptimizeCompletedEvent, RoutePublishedEvent, RouteRescueFailedEvent

logger = logging.getLogger(__name__)
STREAM_NAME = "route_stream"
CONSUMER_GROUP = "control-tower-routes"


async def ensure_consumer_group(redis_client) -> None:
    try:
        await redis_client.xgroup_create(STREAM_NAME, CONSUMER_GROUP, id="0-0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def _handle_message(redis_client, message_id: str, fields: dict[str, str]) -> None:
    if fields.get("event_type") == "route.rescue_requested":
        # Routing Worker consumes this command in its own consumer group.
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return

    if fields.get("event_type") == "route.rescue_failed":
        try:
            event = RouteRescueFailedEvent.model_validate(fields)
        except (ValidationError, ValueError, TypeError) as exc:
            logger.warning("Dropping malformed rescue result %s: %s", fields.get("event_id", message_id), exc)
            await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
            return
        await FleetStateManager(redis_client).release_rescue_lock(event.route_id, event.request_event_id)
        await websocket_manager.broadcast({
            "type": "rescue.failed", "route_id": event.route_id,
            "reason": event.reason, "expected_version": event.expected_version,
            "request_event_id": event.request_event_id,
        })
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return

    if fields.get("event_type") == "dispatch.optimize_completed":
        try:
            event = DispatchOptimizeCompletedEvent.model_validate(fields)
        except (ValidationError, ValueError, TypeError) as exc:
            logger.warning("Dropping malformed dispatch result %s: %s", fields.get("event_id", message_id), exc)
            await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
            return
        await websocket_manager.broadcast({"type": "dispatch.completed", **event.model_dump(mode="json")})
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return

    try:
        event = RoutePublishedEvent.model_validate(fields)
    except (ValidationError, ValueError, TypeError) as exc:
        logger.warning("Dropping malformed route event %s: %s", fields.get("event_id", message_id), exc)
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return

    state = FleetStateManager(redis_client)
    changed = await state.apply_route(event.model_dump(mode="json"))
    current_version = await redis_client.hget(f"fleet:route:{event.route_id}", "version")
    if changed or current_version == str(event.version):
        progress = await state.route_progress(event.route_id)
        await websocket_manager.broadcast({
            "type": "route.upserted", "route_id": event.route_id,
            "version": event.version, "status": event.status, "driver_id": event.driver_id,
            "warehouse_id": event.warehouse_id,
            "driver_name": event.driver_name, "vehicle_id": event.vehicle_id,
            "vehicle_registration": event.vehicle_registration,
            "total": progress["total"] if progress else len(event.stops),
            "done": progress["done"] if progress else 0,
            "failed": progress["failed"] if progress else 0,
            "stops": [stop.model_dump(mode="json") for stop in event.stops],
            "rescue_pending": False,
        })
    await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)


async def run_route_consumer(on_ready: Callable[[], None]) -> None:
    redis_client = await get_redis_client()
    consumer_name = f"control-tower-routes-{uuid.uuid4().hex}"
    await ensure_consumer_group(redis_client)
    on_ready()
    claim_cursor = "0-0"
    while True:
        claimed = await redis_client.xautoclaim(
            STREAM_NAME, CONSUMER_GROUP, consumer_name,
            min_idle_time=config.consumer_min_idle_ms, start_id=claim_cursor, count=10,
        )
        claim_cursor = claimed[0] if claimed and claimed[0] != "0-0" else "0-0"
        for message_id, fields in (claimed[1] if claimed and len(claimed) > 1 else []):
            await _handle_message(redis_client, message_id, fields)
        messages = await redis_client.xreadgroup(
            CONSUMER_GROUP, consumer_name, {STREAM_NAME: ">"}, count=10, block=5000,
        )
        for stream_name, entries in messages:
            for message_id, fields in entries:
                await _handle_message(redis_client, message_id, fields)
