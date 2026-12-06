"""Warehouse selection for merchant handoff."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db_models.models import Order, Warehouse


async def select_warehouse(db: AsyncSession, order: Order) -> Warehouse | None:
    """Choose the nearest active warehouse to an order's customer drop-off via GiST KNN."""
    return await db.scalar(
        select(Warehouse)
        .where(Warehouse.is_active.is_(True))
        .order_by(Warehouse.location.op("<->")(order.delivery_location), Warehouse.id)
        .limit(1)
    )
