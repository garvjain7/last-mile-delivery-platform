"""Consume dispatcher optimization requests and publish committed routes."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone

from pydantic import ValidationError
from redis.exceptions import ResponseError

from services.routing_worker.app.consumers.dispatch_service import (
    DispatchRequestRejected,
    optimize_dispatch_request,
)
from streaming.client import get_redis_client
from streaming.schemas.events import DispatchOptimizeCompletedEvent

logger = logging.getLogger(__name__)
STREAM_NAME = "orders_stream"
ROUTE_STREAM_NAME = "route_stream"
CONSUMER_GROUP = "routing-workers"
CLAIM_IDLE_MS = 60_000
BATCH_SIZE = 10


async def ensure_consumer_group(redis_client) -> None:
    try:
        await redis_client.xgroup_create(STREAM_NAME, CONSUMER_GROUP, id="0-0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def _publish_routes(redis_client, route_events: list[dict]) -> None:
    for event in route_events:
        fields = dict(event)
        fields["stops"] = json.dumps(fields["stops"], separators=(",", ":"))
        await redis_client.xadd(ROUTE_STREAM_NAME, fields, maxlen=50_000, approximate=True)


async def _publish_dispatch_result(redis_client, result: dict) -> None:
    fields = dict(result)
    for field in ("assigned_order_ids", "unassigned_order_ids", "route_ids"):
        fields[field] = json.dumps(fields[field], separators=(",", ":"))
    await redis_client.xadd(ROUTE_STREAM_NAME, fields, maxlen=50_000, approximate=True)


async def _handle_message(redis_client, message_id: str, fields: dict[str, str]) -> None:
    if fields.get("event_type") != "dispatch.optimize_requested":
        # Order-created and merchant-handoff events remain durable inputs for
        # Core API's read model; routing currently runs only on explicit batches.
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return

    try:
        result = await optimize_dispatch_request(fields)
    except (DispatchRequestRejected, ValidationError, ValueError, TypeError) as exc:
        logger.warning("Acknowledging rejected dispatch request %s: %s", fields.get("event_id"), exc)
        rejection = DispatchOptimizeCompletedEvent(
            event_id=str(uuid.uuid4()), request_event_id=fields.get("event_id", ""),
            assigned_order_ids=[], unassigned_order_ids=[], route_ids=[],
            rejection_reason=str(exc)[:500],
            completed_at=datetime.now(timezone.utc).isoformat(),
        ).model_dump(mode="json")
        await _publish_dispatch_result(redis_client, rejection)
        await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
        return

    # The routing service commits routes and order transitions before returning.
    # Keep the command pending if publication fails; deterministic route IDs let
    # a reclaimed command republish the already-committed route snapshots.
    await _publish_routes(redis_client, result["route_events"])
    await _publish_dispatch_result(redis_client, result["completion"])
    await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)


async def _recover_pending(redis_client, consumer_name: str, cursor: str) -> str:
    claimed = await redis_client.xautoclaim(
        STREAM_NAME, CONSUMER_GROUP, consumer_name,
        min_idle_time=CLAIM_IDLE_MS, start_id=cursor, count=BATCH_SIZE,
    )
    next_cursor = claimed[0] if claimed and claimed[0] != "0-0" else "0-0"
    for message_id, fields in (claimed[1] if claimed and len(claimed) > 1 else []):
        await _handle_message(redis_client, message_id, fields)
    return next_cursor


async def run_orders_consumer() -> None:
    """Read batches with XREADGROUP and lazily recover abandoned pending work."""
    redis_client = await get_redis_client()
    consumer_name = f"routing-worker-{uuid.uuid4().hex}"
    await ensure_consumer_group(redis_client)
    claim_cursor = "0-0"

    while True:
        claim_cursor = await _recover_pending(redis_client, consumer_name, claim_cursor)
        messages = await redis_client.xreadgroup(
            CONSUMER_GROUP, consumer_name, {STREAM_NAME: ">"},
            count=BATCH_SIZE, block=5_000,
        )
        for _stream_name, entries in messages:
            for message_id, fields in entries:
                await _handle_message(redis_client, message_id, fields)
