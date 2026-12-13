"""Persist driver execution events from Redis Streams into the system of record."""

from __future__ import annotations

import asyncio
import logging
import socket
from datetime import datetime, timezone
from uuid import UUID, uuid4

from pydantic import ValidationError
from redis.exceptions import ResponseError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from db_models.models import (
    AttemptOutcome, DeliveryAttempt, DeliveryException, DeliveryProof, Driver,
    DriverStatus, FailureReason, Order, OrderEvent, OrderStatus, PackageScan,
    ProcessedEvent, Route, RouteStatus, RouteStop, StopStatus,
)
from services.routing_worker.app.database.connection import async_session_factory
from streaming.client import get_redis_client
from streaming.schemas.events import (
    DriverEvidenceCapturedEvent, DriverOtpVerifiedEvent, DriverPickupConfirmedEvent,
    DriverRouteStartedEvent, DriverTelemetryEvent,
)

logger = logging.getLogger(__name__)
STREAM_NAME = "driver_events_stream"
GROUP_NAME = "routing-terminal-events"
CONSUMER_NAME = f"{socket.gethostname()}-{uuid4().hex[:8]}"
BATCH_SIZE = 50
CLAIM_IDLE_MS = 60_000
RECEIPT_TTL_SECONDS = 7 * 24 * 60 * 60


class InvalidDriverEvent(Exception):
    """A permanently invalid driver event; save its rejection and acknowledge it."""


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def _route_stop(session, route_id: UUID, order_id: UUID, driver_id: UUID):
    result = await session.execute(
        select(RouteStop, Route, Order)
        .join(Route, RouteStop.route_id == Route.id)
        .join(Order, RouteStop.order_id == Order.id)
        .where(
            Route.id == route_id, Route.driver_id == driver_id,
            Route.status == RouteStatus.in_progress, RouteStop.order_id == order_id,
        )
        .with_for_update()
    )
    row = result.one_or_none()
    if row is None:
        raise InvalidDriverEvent("Event does not identify a stop on the driver's active route.")
    return row


async def _require_pickup_confirmation(session, route_id: UUID) -> None:
    count = await session.scalar(select(func.count()).select_from(PackageScan).where(
        PackageScan.route_id == route_id, PackageScan.event_type == "pickup.confirmed",
    ))
    if not count:
        raise InvalidDriverEvent("Warehouse pickup has not been confirmed for this route.")


async def _apply_telemetry(session, event: DriverTelemetryEvent, redis_client) -> tuple[UUID, UUID]:
    stop, route, order = await _route_stop(
        session, UUID(event.current_route_id), UUID(event.order_id), UUID(event.driver_id),
    )
    await _require_pickup_confirmation(session, route.id)
    if event.event_type == "stop.arrived":
        if stop.status != StopStatus.pending:
            raise InvalidDriverEvent("Only an open stop can be marked as arrived.")
        if stop.arrived_at is None:
            stop.arrived_at = _timestamp(event.timestamp)
            stop.updated_at = stop.arrived_at
        return route.id, stop.id

    if stop.status != StopStatus.pending:
        raise InvalidDriverEvent("Only an open stop can receive a delivery outcome.")
    now = _timestamp(event.timestamp)
    if event.event_type == "delivery.completed":
        verification = await redis_client.hgetall(f"delivery:verification:{order.id}")
        if not verification.get("verified_at") or verification.get("status") == "completed":
            raise InvalidDriverEvent("Customer delivery code has not been verified.")
        photo_count = await session.scalar(
            select(func.count()).select_from(DeliveryProof).where(
                DeliveryProof.route_stop_id == stop.id,
                DeliveryProof.driver_id == event.driver_id,
                DeliveryProof.proof_type == "photo",
            )
        )
        if int(photo_count or 0) < 2:
            raise InvalidDriverEvent("At least two saved proof photos are required to complete delivery.")
        stop.status = StopStatus.delivered
        stop.failure_reason = None
        stop.failure_notes = None
        target_order_status = OrderStatus.delivered
        outcome = AttemptOutcome.delivered
        failure_reason = None
    else:
        if not event.failure_reason:
            raise InvalidDriverEvent("A failure reason is required.")
        failure_reason = FailureReason(event.failure_reason)
        stop.status = StopStatus.failed
        stop.failure_reason = failure_reason
        stop.failure_notes = event.failure_notes
        target_order_status = OrderStatus.returned if event.return_to_hub else OrderStatus.attempt_failed
        outcome = AttemptOutcome.failed
        session.add(DeliveryException(
            route_id=route.id, order_id=order.id, driver_id=event.driver_id,
            failure_reason=failure_reason, notes=event.failure_notes,
            return_to_hub=event.return_to_hub,
        ))

    stop.completed_at = now
    stop.updated_at = now
    order_status = order.status
    session.add(DeliveryAttempt(
        order_id=order.id, route_stop_id=stop.id, driver_id=event.driver_id,
        outcome=outcome, failure_reason=failure_reason,
        client_event_id=event.event_id, occurred_at=now,
    ))
    if order_status != target_order_status:
        session.add(OrderEvent(
            order_id=order.id, from_status=order_status, to_status=target_order_status,
            route_stop_id=stop.id, actor_user_id=event.driver_id, occurred_at=now,
        ))
        order.status = target_order_status
        order.updated_at = now

    remaining = await session.scalar(
        select(func.count()).select_from(RouteStop).where(
            RouteStop.route_id == route.id, RouteStop.status == StopStatus.pending,
        )
    )
    if not remaining:
        route.status = RouteStatus.completed
        route.completed_at = now
        route.updated_at = now
        driver = await session.scalar(select(Driver).where(Driver.user_id == event.driver_id).with_for_update())
        if driver and driver.status == DriverStatus.on_route:
            driver.status = DriverStatus.available
            driver.updated_at = now
    return route.id, stop.id


async def _apply_event(session, fields: dict[str, str], redis_client) -> tuple[UUID | None, UUID | None]:
    event_type = fields.get("event_type")
    if event_type == "route.started":
        event = DriverRouteStartedEvent.model_validate(fields)
        route = await session.scalar(select(Route).where(
            Route.id == event.route_id, Route.driver_id == event.driver_id,
            Route.status == RouteStatus.in_progress,
        ).with_for_update())
        if route is None:
            raise InvalidDriverEvent("Route-start event does not match an active assigned route.")
        return event.route_id, None

    if event_type == "pickup.confirmed":
        event = DriverPickupConfirmedEvent.model_validate(fields)
        existing_pickups = await session.scalars(select(PackageScan.order_id).where(
            PackageScan.route_id == event.route_id, PackageScan.event_type == "pickup.confirmed",
        ))
        existing_order_ids = set(existing_pickups.all())
        if existing_order_ids:
            if existing_order_ids != set(event.scanned_order_ids):
                raise InvalidDriverEvent("Pickup confirmation does not match the already recorded route manifest.")
            return event.route_id, None
        result = await session.execute(
            select(RouteStop, Order)
            .join(Route, RouteStop.route_id == Route.id)
            .join(Order, RouteStop.order_id == Order.id)
            .where(
                Route.id == event.route_id, Route.driver_id == event.driver_id,
                Route.status == RouteStatus.in_progress,
                RouteStop.status == StopStatus.pending,
            )
            .with_for_update()
        )
        rows = result.all()
        if not rows or {order.id for _, order in rows} != set(event.scanned_order_ids):
            raise InvalidDriverEvent("Pickup confirmation must include every open parcel on this route.")
        now = _timestamp(event.timestamp)
        for stop, order in rows:
            if order.status == OrderStatus.assigned:
                session.add(OrderEvent(
                    order_id=order.id, from_status=order.status,
                    to_status=OrderStatus.out_for_delivery, route_stop_id=stop.id,
                    actor_user_id=event.driver_id, occurred_at=now,
                ))
                order.status = OrderStatus.out_for_delivery
                order.updated_at = now
            elif order.status != OrderStatus.out_for_delivery:
                raise InvalidDriverEvent("Picked up order is not assigned to this route for delivery.")
            session.add(PackageScan(
                route_id=event.route_id, route_stop_id=stop.id, order_id=order.id,
                driver_id=event.driver_id, stage="pickup", tracking_token=order.tracking_token,
                is_valid=True, event_type="pickup.confirmed", scanned_at=now,
            ))
        return event.route_id, None

    if event_type == "delivery.otp_verified":
        event = DriverOtpVerifiedEvent.model_validate(fields)
        _, route, _ = await _route_stop(session, event.route_id, event.order_id, event.driver_id)
        await _require_pickup_confirmation(session, route.id)
        if route.status != RouteStatus.in_progress:
            raise InvalidDriverEvent("OTP verification does not match the active route.")
        state = await redis_client.hgetall(f"delivery:verification:{event.order_id}")
        if not state.get("verified_at"):
            raise InvalidDriverEvent("Customer delivery code is not verified in Redis.")
        return route.id, await session.scalar(select(RouteStop.id).where(
            RouteStop.route_id == route.id, RouteStop.order_id == event.order_id,
        ))

    if event_type == "pod.captured":
        event = DriverEvidenceCapturedEvent.model_validate(fields)
        stop, route, _ = await _route_stop(session, event.route_id, event.order_id, event.driver_id)
        await _require_pickup_confirmation(session, route.id)
        verification = await redis_client.hgetall(f"delivery:verification:{event.order_id}")
        if not verification.get("verified_at"):
            raise InvalidDriverEvent("Customer delivery code has not been verified.")
        if stop.status != StopStatus.pending:
            raise InvalidDriverEvent("Proof photos can only be added to an open stop.")
        existing_proof = await session.scalar(select(DeliveryProof.id).where(
            DeliveryProof.object_key == event.object_key,
        ))
        if existing_proof is not None:
            return route.id, stop.id
        photo_count = await session.scalar(select(func.count()).select_from(DeliveryProof).where(
            DeliveryProof.route_stop_id == stop.id, DeliveryProof.driver_id == event.driver_id,
            DeliveryProof.proof_type == "photo",
        ))
        if int(photo_count or 0) >= 5:
            raise InvalidDriverEvent("A stop can have at most five proof photos.")
        session.add(DeliveryProof(
            route_id=route.id, route_stop_id=stop.id, order_id=event.order_id,
            driver_id=event.driver_id, proof_type="photo", object_key=event.object_key,
            captured_at=_timestamp(event.timestamp),
        ))
        return route.id, stop.id

    if event_type in {"stop.arrived", "delivery.completed", "delivery.failed"}:
        event = DriverTelemetryEvent.model_validate(fields)
        return await _apply_telemetry(session, event, redis_client)

    raise InvalidDriverEvent("Unsupported driver event type.")


async def _process_message(redis_client, message_id: str, raw_fields: dict[str, str]) -> None:
    fields = {str(key): str(value) for key, value in raw_fields.items()}
    try:
        event_id = UUID(fields["event_id"])
        driver_id = UUID(fields["driver_id"])
        event_type = fields["event_type"]
    except (KeyError, ValueError, TypeError):
        logger.warning("Acknowledging driver event with invalid identity; stream id=%s", message_id)
        await redis_client.xack(STREAM_NAME, GROUP_NAME, message_id)
        return

    # Location pings are idempotent hot-state writes in the Control Tower hash.
    # Do not add a Postgres dedupe lookup for this event category.
    if event_type == "driver.location.updated":
        await redis_client.xack(STREAM_NAME, GROUP_NAME, message_id)
        return

    terminal_event = event_type in {"delivery.completed", "delivery.failed"}
    receipt_key = f"driver:event:receipt:{event_id}"
    committed_delivery_id = None
    redis_order_state = None
    receipt_status = "committed"
    reject_reason = None
    async with async_session_factory() as session:
        if terminal_event:
            claim = await session.execute(
                insert(ProcessedEvent)
                .values(event_id=event_id, event_type=event_type, driver_id=driver_id,
                        status="rejected", reject_reason="Event processing did not complete.")
                .on_conflict_do_nothing(index_elements=[ProcessedEvent.event_id])
                .returning(ProcessedEvent.event_id)
            )
            if claim.scalar_one_or_none() is None:
                previous = await session.execute(select(
                    ProcessedEvent.status, ProcessedEvent.reject_reason,
                ).where(ProcessedEvent.event_id == event_id))
                previous_status, previous_reason = previous.one()
                await session.rollback()
                if previous_status == "committed" and event_type == "delivery.completed":
                    await redis_client.delete(f"delivery:verification:{fields.get('order_id', '')}")
                await redis_client.hset(receipt_key, mapping={
                    "driver_id": str(driver_id), "status": previous_status or "rejected",
                    "reject_reason": previous_reason or "",
                })
                await redis_client.expire(receipt_key, RECEIPT_TTL_SECONDS)
                await redis_client.xack(STREAM_NAME, GROUP_NAME, message_id)
                return

        try:
            route_id, stop_id = await _apply_event(session, fields, redis_client)
        except (ValidationError, InvalidDriverEvent, ValueError, TypeError, KeyError) as exc:
            if isinstance(exc, ValidationError):
                reject_reason = "; ".join(error["msg"] for error in exc.errors(include_input=False, include_context=False))
            else:
                reject_reason = str(exc)
            receipt_status = "rejected"
            if terminal_event:
                await session.execute(update(ProcessedEvent).where(ProcessedEvent.event_id == event_id).values(
                    status="rejected", reject_reason=reject_reason or "Invalid driver event.",
                ))
                await session.commit()
            else:
                await session.rollback()
            logger.info("Rejected driver event %s (%s): %s", event_id, event_type, reject_reason)
        else:
            if terminal_event:
                await session.execute(update(ProcessedEvent).where(ProcessedEvent.event_id == event_id).values(
                    status="committed", reject_reason=None, route_id=route_id, route_stop_id=stop_id,
                ))
            await session.commit()
            if event_type == "delivery.completed":
                committed_delivery_id = fields.get("order_id")
            elif event_type == "delivery.failed":
                redis_order_state = (fields.get("order_id"), "attempt_failed")
            elif event_type == "delivery.otp_verified":
                redis_order_state = (fields.get("order_id"), "verified")
            elif event_type == "stop.arrived":
                redis_order_state = (fields.get("order_id"), "out_for_delivery")

    if committed_delivery_id:
        await redis_client.delete(f"delivery:verification:{committed_delivery_id}")
    if redis_order_state and redis_order_state[0]:
        await redis_client.hset(
            f"delivery:verification:{redis_order_state[0]}",
            mapping={"status": redis_order_state[1], "updated_at": datetime.now(timezone.utc).isoformat()},
        )
    await redis_client.hset(receipt_key, mapping={
        "driver_id": str(driver_id), "status": receipt_status,
        "reject_reason": reject_reason or "",
    })
    await redis_client.expire(receipt_key, RECEIPT_TTL_SECONDS)
    await redis_client.xack(STREAM_NAME, GROUP_NAME, message_id)


async def _ensure_consumer_group(redis_client) -> None:
    try:
        await redis_client.xgroup_create(STREAM_NAME, GROUP_NAME, id="0-0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def run_terminal_events_consumer() -> None:
    """Consume driver events; commit Postgres changes before acknowledging entries."""
    redis_client = await get_redis_client()
    await _ensure_consumer_group(redis_client)
    logger.info("Driver event persistence started (group=%s consumer=%s)", GROUP_NAME, CONSUMER_NAME)
    while True:
        try:
            claimed = await redis_client.xautoclaim(
                STREAM_NAME, GROUP_NAME, CONSUMER_NAME,
                min_idle_time=CLAIM_IDLE_MS, start_id="0-0", count=BATCH_SIZE,
            )
            for message_id, fields in claimed[1]:
                await _process_message(redis_client, message_id, fields)
            batches = await redis_client.xreadgroup(
                GROUP_NAME, CONSUMER_NAME, {STREAM_NAME: ">"},
                count=BATCH_SIZE, block=5_000,
            )
            for _, entries in batches:
                for message_id, fields in entries:
                    await _process_message(redis_client, message_id, fields)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Driver event batch failed; unacknowledged entries will be retried.")
            await asyncio.sleep(1)
