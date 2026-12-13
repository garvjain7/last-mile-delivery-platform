"""Consume all driver events and update Redis before broadcasting each delta."""

import logging
import uuid
from collections.abc import Callable

from pydantic import ValidationError
from redis.exceptions import ResponseError

from services.control_tower.app.config import config
from services.control_tower.app.fleet_state.manager import FleetStateManager
from services.control_tower.app.websockets.manager import manager as websocket_manager
from streaming.client import get_redis_client

logger = logging.getLogger(__name__)
STREAM_NAME = "driver_events_stream"
CONSUMER_GROUP = "control-tower"


async def ensure_consumer_group(redis_client) -> None:
    try:
        await redis_client.xgroup_create(STREAM_NAME, CONSUMER_GROUP, id="0-0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def _process_event(redis_client, fields: dict[str, str]) -> list[dict]:
    state = FleetStateManager(redis_client)
    event_type = fields.get("event_type")
    event_id = fields.get("event_id", "unknown")
    driver_id = fields.get("driver_id")

    if event_type == "driver.location.updated":
        if not driver_id or not fields.get("latitude") or not fields.get("longitude") or not fields.get("timestamp"):
            raise ValueError("location event missing required fields")
        try:
            latitude, longitude = float(fields["latitude"]), float(fields["longitude"])
        except ValueError as exc:
            raise ValueError("location event has invalid coordinates") from exc
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("location event coordinates are out of range")
        await state.apply_location({**fields, "latitude": latitude, "longitude": longitude})
        # A reclaimed message may have committed to Redis before a process
        # restart interrupted its WebSocket broadcast. Re-broadcast the current
        # hash on replay; this avoids a second event-deduplication store.
        current = await redis_client.hgetall(f"fleet:driver:active:{driver_id}")
        if not current:
            return []
        return [{
            "type": "driver.updated", "driver_id": driver_id,
            "lat": float(current["lat"]), "lng": float(current["lng"]),
            "last_ping": current["last_ping"],
            "current_route_id": current.get("current_route_id") or None,
            "status": current.get("status", "idle"),
        }]

    if event_type == "stop.arrived":
        if not driver_id or not fields.get("order_id"):
            raise ValueError("arrival event missing driver_id or order_id")
        return [await state.apply_arrival(driver_id, fields["order_id"])]

    if event_type == "route.started":
        route_id = fields.get("current_route_id") or fields.get("route_id")
        if not driver_id or not route_id:
            raise ValueError("route-start event missing driver_id or route_id")
        return [await state.apply_route_started(driver_id, route_id)]

    if event_type in {"pickup.confirmed", "delivery.otp_verified", "pod.captured"}:
        route_id = fields.get("route_id") or fields.get("current_route_id")
        if not driver_id or not route_id or not fields.get("order_id"):
            raise ValueError(f"{event_type} event is missing route or order identity")
        return [await state.apply_driver_checkpoint({**fields, "route_id": route_id})]

    if event_type in {"delivery.completed", "delivery.failed"}:
        if not driver_id or not fields.get("order_id"):
            raise ValueError("terminal event missing driver_id or order_id")
        delta = await state.apply_terminal(fields, event_type)
        return [delta] if delta else []

    logger.warning("Acknowledging unsupported driver event %s (%s)", event_type, event_id)
    return []


async def _handle_message(redis_client, message_id: str, fields: dict[str, str]) -> None:
    try:
        deltas = await _process_event(redis_client, fields)
    except (ValueError, KeyError, TypeError, ValidationError) as exc:
        logger.warning("Dropping malformed driver event %s: %s", fields.get("event_id", message_id), exc)
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return
    for delta in deltas:
        await websocket_manager.broadcast(delta)
    await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)


async def run_telemetry_consumer(on_ready: Callable[[], None]) -> None:
    redis_client = await get_redis_client()
    consumer_name = f"control-tower-{uuid.uuid4().hex}"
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
