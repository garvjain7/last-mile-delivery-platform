"""Consume route rescue commands and publish versioned route revisions."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone

from pydantic import ValidationError
from redis.exceptions import ResponseError

from services.routing_worker.app.consumers.rescue_service import RescueRequestRejected, replan_rescue
from streaming.client import get_redis_client
from streaming.schemas.events import RouteRescueFailedEvent

logger = logging.getLogger(__name__)
STREAM_NAME = "route_stream"
CONSUMER_GROUP = "routing-rescue-workers"
BATCH_SIZE = 10
CLAIM_IDLE_MS = 60_000


async def ensure_consumer_group(redis_client) -> None:
    try:
        await redis_client.xgroup_create(STREAM_NAME, CONSUMER_GROUP, id="0-0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def _handle_message(redis_client, message_id: str, fields: dict[str, str]) -> None:
    if fields.get("event_type") != "route.rescue_requested":
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return
    try:
        route_event = await replan_rescue(fields, redis_client)
    except (RescueRequestRejected, ValidationError, ValueError, TypeError) as exc:
        logger.warning("Rescue request %s rejected: %s", fields.get("event_id"), exc)
        try:
            await redis_client.xadd(STREAM_NAME, RouteRescueFailedEvent(
                event_id=str(uuid.uuid4()), request_event_id=fields.get("event_id", ""),
                route_id=fields.get("route_id", ""),
                expected_version=max(1, int(fields.get("expected_version", "1"))),
                reason=str(exc)[:500], failed_at=datetime.now(timezone.utc).isoformat(),
            ).model_dump(mode="json"), maxlen=50_000, approximate=True)
        except (ValueError, TypeError):
            logger.exception("Invalid rescue failure event for %s", fields.get("event_id"))
            await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
            return
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return

    await redis_client.xadd(STREAM_NAME, {
        **route_event,
        "stops": json.dumps(route_event["stops"], separators=(",", ":")),
    }, maxlen=50_000, approximate=True)
    await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)


async def _claim_batch(redis_client, consumer_name: str, cursor: str) -> str:
    claimed = await redis_client.xautoclaim(
        STREAM_NAME, CONSUMER_GROUP, consumer_name, min_idle_time=CLAIM_IDLE_MS,
        start_id=cursor, count=BATCH_SIZE,
    )
    next_cursor = claimed[0] if claimed and claimed[0] != "0-0" else "0-0"
    for message_id, fields in (claimed[1] if claimed and len(claimed) > 1 else []):
        await _handle_message(redis_client, message_id, fields)
    return next_cursor


async def run_rescue_consumer() -> None:
    redis_client = await get_redis_client()
    consumer_name = f"routing-rescue-{uuid.uuid4().hex}"
    await ensure_consumer_group(redis_client)
    cursor = "0-0"
    while True:
        cursor = await _claim_batch(redis_client, consumer_name, cursor)
        messages = await redis_client.xreadgroup(
            CONSUMER_GROUP, consumer_name, {STREAM_NAME: ">"}, count=BATCH_SIZE, block=5_000,
        )
        for _stream, entries in messages:
            for message_id, fields in entries:
                await _handle_message(redis_client, message_id, fields)
