"""Transactional merchant order actions and read projections."""

from __future__ import annotations

import logging
import asyncio
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from db_models.models import Merchant, Order, OrderEvent, OrderReason, OrderStatus, Vehicle, Warehouse
from services.core_api.app.config import config
from services.core_api.app.merchant.deps import MerchantContext
from services.core_api.app.merchant.schemas import ParcelInput
from services.core_api.app.merchant.warehouse_select import select_warehouse
from streaming.client import add_to_stream
from streaming.schemas.events import OrderSentEvent

logger = logging.getLogger(__name__)
_FLEET_CAPACITY: tuple[float, float, float] | None = None
_FLEET_CAPACITY_LOCK = asyncio.Lock()


async def fleet_capacity(db: AsyncSession) -> tuple[float, float] | None:
    """Return active-fleet maximum weight and volume, cached for five minutes as specified for v1."""
    global _FLEET_CAPACITY
    now = datetime.now(timezone.utc).timestamp()
    if _FLEET_CAPACITY is not None and now - _FLEET_CAPACITY[2] < 300:
        return _FLEET_CAPACITY[0], _FLEET_CAPACITY[1]
    async with _FLEET_CAPACITY_LOCK:
        now = datetime.now(timezone.utc).timestamp()
        if _FLEET_CAPACITY is not None and now - _FLEET_CAPACITY[2] < 300:
            return _FLEET_CAPACITY[0], _FLEET_CAPACITY[1]
        result = await db.execute(select(func.max(Vehicle.max_weight_kg), func.max(Vehicle.max_volume_m3)).where(Vehicle.is_active.is_(True)))
        weight, volume = result.one()
        if weight is None or volume is None:
            return None
        _FLEET_CAPACITY = (float(weight), float(volume), now)
        return _FLEET_CAPACITY[0], _FLEET_CAPACITY[1]
def _error(status_code: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "detail": message, **extra})


async def _publish_order_sent(order: Order, merchant_id: uuid.UUID, warehouse_id: uuid.UUID, dropoff_location: str) -> None:
    event = OrderSentEvent(
        event_id=str(uuid.uuid4()), order_id=str(order.id), merchant_id=str(merchant_id),
        warehouse_id=str(warehouse_id), dropoff_location=dropoff_location,
        dropoff_raw_address=order.delivery_address,
        time_window=(f"{order.window_earliest.isoformat()}/{order.window_latest.isoformat()}"
                     if order.window_earliest and order.window_latest else ""),
        weight_kg=float(order.weight_kg), volume_m3=float(order.volume_m3),
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    try:
        await add_to_stream("orders_stream", event.model_dump(mode="json"))
    except Exception:
        logger.exception("Order %s committed but publishing order.sent failed", order.id)


async def send_order(
    db: AsyncSession, ctx: MerchantContext, order_id: uuid.UUID,
    *, parcel_confirmed: bool, parcel: ParcelInput | None, internal_ref: str | None,
) -> tuple[Order, Warehouse | None]:
    merchant_id, actor_user_id = ctx.merchant.id, ctx.user.id
    if not parcel_confirmed:
        raise _error(422, "PARCEL_NOT_CONFIRMED", "Confirm the parcel measurements before handoff.")
    if db.in_transaction():
        await db.rollback()

    sent_order: Order | None = None
    warehouse: Warehouse | None = None
    location_text: str | None = None
    try:
        async with db.begin():
            order = await db.scalar(
                select(Order).where(Order.id == order_id, Order.merchant_id == merchant_id).with_for_update()
            )
            if order is None:
                raise _error(404, "ORDER_NOT_FOUND", "Order not found.")
            if order.status == OrderStatus.sent:
                return order, await db.get(Warehouse, order.warehouse_id) if order.warehouse_id else None
            if order.status != OrderStatus.placed:
                raise _error(409, "INVALID_STATE", "Only placed orders can be sent.", current_status=order.status.value)

            if parcel is not None:
                capacity = await fleet_capacity(db)
                if capacity is None or parcel.weight_kg > capacity[0] or parcel.volume_m3 > capacity[1]:
                    raise _error(422, "PARCEL_EXCEEDS_FLEET_CAPACITY", "Parcel measurements exceed the active fleet capacity.")

            warehouse = await select_warehouse(db, order)
            if warehouse is None:
                raise _error(409, "NO_WAREHOUSE_AVAILABLE", "No active warehouse zone with configured capacity can accept this order.")
            before = {"weight_kg": float(order.weight_kg), "volume_m3": float(order.volume_m3)}
            updated = await db.scalar(
                update(Order)
                .where(Order.id == order.id, Order.merchant_id == merchant_id, Order.status == OrderStatus.placed)
                .values(status=OrderStatus.sent, warehouse_id=warehouse.id,
                        weight_kg=parcel.weight_kg if parcel else order.weight_kg,
                        volume_m3=parcel.volume_m3 if parcel else order.volume_m3,
                        merchant_order_ref=internal_ref.strip() if internal_ref and internal_ref.strip() else order.merchant_order_ref,
                        updated_at=func.now())
                .returning(Order.id)
            )
            if updated is None:
                current = await db.scalar(select(Order).where(Order.id == order.id, Order.merchant_id == merchant_id))
                if current is None:
                    raise _error(404, "ORDER_NOT_FOUND", "Order not found.")
                if current.status == OrderStatus.sent:
                    return current, await db.get(Warehouse, current.warehouse_id) if current.warehouse_id else None
                raise _error(409, "INVALID_STATE", "Order state changed before handoff.", current_status=current.status.value)
            await db.refresh(order)
            db.add(OrderEvent(order_id=order.id, from_status=OrderStatus.placed, to_status=OrderStatus.sent,
                actor_user_id=actor_user_id, metadata_json={"parcel_confirmed": True,
                    "parcel_before": before,
                    "parcel_after": {"weight_kg": float(order.weight_kg), "volume_m3": float(order.volume_m3)}}))
            await db.flush()
            location_text = await db.scalar(
                select(func.ST_AsText(Order.delivery_location)).where(Order.id == order.id)
            )
            sent_order = order
    except IntegrityError as exc:
        await db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint in {"orders_merchant_id_merchant_order_ref_key", "uq_orders_merchant_ref"}:
            raise _error(409, "REF_ALREADY_USED", "That merchant reference is already in use.") from exc
        raise

    if sent_order and warehouse and location_text:
        await _publish_order_sent(sent_order, merchant_id, warehouse.id, location_text)
    return sent_order or order, warehouse


async def reject_order(db: AsyncSession, ctx: MerchantContext, order_id: uuid.UUID, reason_code: str, note: str | None) -> Order:
    merchant_id, actor_user_id = ctx.merchant.id, ctx.user.id
    if reason_code == "other" and not (note or "").strip():
        raise _error(422, "REASON_NOTE_REQUIRED", "A note is required when the reason is other.")
    if db.in_transaction():
        await db.rollback()
    async with db.begin():
        order = await db.scalar(select(Order).where(Order.id == order_id, Order.merchant_id == merchant_id).with_for_update())
        if order is None:
            raise _error(404, "ORDER_NOT_FOUND", "Order not found.")
        if order.status != OrderStatus.placed:
            raise _error(409, "INVALID_STATE", "Only placed orders can be rejected.", current_status=order.status.value)
        updated_id = await db.scalar(update(Order).where(Order.id == order.id, Order.merchant_id == merchant_id,
            Order.status == OrderStatus.placed).values(status=OrderStatus.cancelled, updated_at=func.now()).returning(Order.id))
        if updated_id is None:
            current = await db.scalar(select(Order).where(Order.id == order.id, Order.merchant_id == ctx.merchant.id))
            raise _error(409, "INVALID_STATE", "Order state changed before rejection.", current_status=current.status.value if current else None)
        db.add(OrderEvent(order_id=order.id, from_status=OrderStatus.placed, to_status=OrderStatus.cancelled,
            actor_user_id=actor_user_id, reason_code=OrderReason(reason_code), note=note.strip() if note else None))
        await db.flush()
        await db.refresh(order)
        return order


async def build_label_rows(db: AsyncSession, ctx: MerchantContext, order_ids: list[uuid.UUID]) -> tuple[list[dict], list[dict]]:
    requested = list(dict.fromkeys(order_ids))
    result = await db.execute(
        select(Order, Warehouse, Merchant.name)
        .join(Merchant, Merchant.id == Order.merchant_id)
        .outerjoin(Warehouse, Warehouse.id == Order.warehouse_id)
        .where(Order.id.in_(requested), Order.merchant_id == ctx.merchant.id)
    ) if requested else None
    by_id = {row[0].id: (row[0], row[1], row[2]) for row in result} if result else {}
    labels, skipped = [], []
    for order_id in requested:
        found = by_id.get(order_id)
        if not found:
            skipped.append({"order_id": str(order_id), "reason": "not_found"})
            continue
        order, warehouse, merchant_name = found
        if order.status != OrderStatus.sent or warehouse is None:
            skipped.append({"order_id": str(order_id), "reason": "not_sent"})
            continue
        labels.append({"order_id": str(order.id), "tracking_token": order.tracking_token,
            "track_url": f"{config.public_base_url.rstrip('/')}/track?code={order.tracking_token}",
            "recipient_name": order.recipient_name, "delivery_address": order.delivery_address,
            "parcel": {"weight_kg": float(order.weight_kg), "volume_m3": float(order.volume_m3)},
            "warehouse": {"code": warehouse.code, "name": warehouse.name, "address": warehouse.address},
            "merchant_name": merchant_name})
    return labels, skipped
