# Accepts pings, dumps immediately to driver_events_stream
# Router handling telemetry, stop status updates, and proof of delivery ingestion.

import asyncio
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, Cookie, File, Form, Header, HTTPException, Request, UploadFile, status
import httpx
from pydantic import ValidationError
from uuid import UUID, uuid4

from services.driver_gateway.app.auth.jwt import verify_driver_jwt
from services.driver_gateway.app.config import config
from services.driver_gateway.app.storage.minio_client import storage
from streaming.client import add_to_stream
from streaming.schemas.events import (
    DriverEvidenceCapturedEvent, DriverOtpVerifiedEvent,
    DriverPickupConfirmedEvent, DriverRouteStartedEvent, DriverTelemetryEvent,
)

router = APIRouter()
logger = logging.getLogger(__name__)
MAX_POD_BYTES = 5 * 1024 * 1024
POD_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def _matches_image_type(content_type: str, body: bytes) -> bool:
    if content_type == "image/jpeg":
        return body.startswith(b"\xff\xd8\xff")
    if content_type == "image/png":
        return body.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/webp":
        return len(body) >= 12 and body.startswith(b"RIFF") and body[8:12] == b"WEBP"
    return False

@router.post("/events", status_code=status.HTTP_202_ACCEPTED)
async def ingest_driver_event(
    event: dict,
    authorization: str | None = Header(default=None),
    access_token: str | None = Cookie(default=None),
):
    """
    Ingest driver location pings or terminal status events and dump immediately to driver_events_stream.
    No database operations performed.
    """
    token = authorization.removeprefix("Bearer ") if authorization and authorization.startswith("Bearer ") else access_token
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid driver token")
    claims = await verify_driver_jwt(token)
    if claims is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid driver token")

    driver_id = claims["driver_id"]
    try:
        event_type = event.get("event_type")
        if event_type == "route.started":
            validated = DriverRouteStartedEvent.model_validate({**event, "driver_id": driver_id})
        elif event_type == "pickup.confirmed":
            validated = DriverPickupConfirmedEvent.model_validate({**event, "driver_id": driver_id})
        elif event_type == "delivery.otp_verified":
            validated = DriverOtpVerifiedEvent.model_validate({**event, "driver_id": driver_id})
        else:
            validated = DriverTelemetryEvent.model_validate({**event, "driver_id": driver_id})
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.errors()) from exc

    await add_to_stream(
        "driver_events_stream",
        validated.model_dump(mode="json"),
    )
    return {"status": "accepted", "event_id": validated.event_id}


@router.post("/pod", status_code=status.HTTP_202_ACCEPTED)
async def upload_pod_photo(
    request: Request,
    event_id: UUID = Form(...),
    route_id: UUID = Form(...),
    order_id: UUID = Form(...),
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
    access_token: str | None = Cookie(default=None),
):
    """Authorize a stop through Core API, store one photo, then publish its key."""
    token = authorization.removeprefix("Bearer ") if authorization and authorization.startswith("Bearer ") else access_token
    claims = await verify_driver_jwt(token) if token else None
    if claims is None:
        raise HTTPException(status_code=401, detail="Invalid driver token.")
    if file.content_type not in POD_TYPES:
        raise HTTPException(status_code=415, detail="Proof photos must be JPEG, PNG, or WebP.")
    body = await file.read(MAX_POD_BYTES + 1)
    await file.close()
    if not body:
        raise HTTPException(status_code=422, detail="Photo is empty.")
    if len(body) > MAX_POD_BYTES:
        raise HTTPException(status_code=413, detail="Each photo must be 5 MB or smaller.")
    if not _matches_image_type(file.content_type, body):
        raise HTTPException(status_code=415, detail="Photo content does not match its declared image type.")
    if not config.core_api_url:
        raise HTTPException(status_code=503, detail="Core API authorization is not configured.")

    forwarded = {
        name: request.headers[name]
        for name in ("cookie", "authorization", "origin", "referer")
        if name in request.headers
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=4.0)) as client:
            authorized = await client.post(
                f"{config.core_api_url.rstrip('/')}/driver/routes/{route_id}/stops/{order_id}/pod-authorize",
                headers=forwarded,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Could not authorize proof upload.") from exc
    if authorized.status_code != status.HTTP_204_NO_CONTENT:
        try:
            detail = authorized.json().get("detail", "Proof upload is not authorized.")
        except (ValueError, AttributeError):
            detail = "Proof upload is not authorized."
        raise HTTPException(status_code=authorized.status_code, detail=detail)

    driver_id = UUID(claims["driver_id"])
    extension = POD_TYPES[file.content_type]
    object_key = f"drivers/{driver_id}/routes/{route_id}/orders/{order_id}/{uuid4()}.{extension}"
    try:
        await asyncio.to_thread(storage.upload_evidence, object_key, body, file.content_type)
        event = DriverEvidenceCapturedEvent(
            event_id=event_id, driver_id=driver_id, route_id=route_id, order_id=order_id,
            object_key=object_key, timestamp=datetime.now(timezone.utc).isoformat(),
        )
        await add_to_stream("driver_events_stream", event.model_dump(mode="json"))
    except Exception as exc:
        logger.exception("POD upload or stream publication failed for route %s order %s", route_id, order_id)
        raise HTTPException(status_code=503, detail="Photo could not be stored and queued.") from exc
    return {"status": "accepted", "event_id": str(event_id), "object_key": object_key}
