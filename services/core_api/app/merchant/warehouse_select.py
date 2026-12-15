"""Capacity-aware warehouse selection for merchant handoff."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db_models.models import Order, OrderStatus, Warehouse


_OPEN_ORDER_STATUSES = (
    OrderStatus.sent,
    OrderStatus.pending,
    OrderStatus.assigned,
    OrderStatus.out_for_delivery,
    OrderStatus.attempt_failed,
)


async def select_warehouse(db: AsyncSession, order: Order) -> Warehouse | None:
    """Choose a configured hub whose zone covers the dropoff and has capacity.

    Candidate warehouses are locked in nearest-first order so concurrent handoffs
    cannot both consume the same remaining capacity. The location GiST KNN order is
    only a tie-breaker; service-area coverage controls eligibility.
    """
    candidates = (await db.scalars(
        select(Warehouse)
        .where(
            Warehouse.is_active.is_(True),
            Warehouse.service_area.is_not(None),
            Warehouse.max_open_weight_kg.is_not(None),
            Warehouse.max_open_volume_m3.is_not(None),
            func.ST_Covers(Warehouse.service_area, order.delivery_location),
        )
        .order_by(Warehouse.location.op("<->")(order.delivery_location), Warehouse.id)
        .with_for_update()
    )).all()

    for warehouse in candidates:
        current_weight, current_volume = (await db.execute(
            select(
                func.coalesce(func.sum(Order.weight_kg), 0),
                func.coalesce(func.sum(Order.volume_m3), 0),
            ).where(
                Order.warehouse_id == warehouse.id,
                Order.status.in_(_OPEN_ORDER_STATUSES),
            )
        )).one()
        if (
            current_weight + order.weight_kg <= warehouse.max_open_weight_kg
            and current_volume + order.volume_m3 <= warehouse.max_open_volume_m3
        ):
            return warehouse
    return None
