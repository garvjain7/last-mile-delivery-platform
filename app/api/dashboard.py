from uuid import UUID

from fastapi import APIRouter, HTTPException, Query

from app.schemas.dashboard import DashboardSummary, WarehouseInventory
from app.services.dashboard_data import (
    get_dashboard_summary,
    get_warehouse_inventory,
)

router = APIRouter(
    prefix="/api/v1/dashboard",
    tags=["Dashboard"],
)


@router.get("/summary", response_model=DashboardSummary)
async def dashboard_summary():
    return await get_dashboard_summary()


@router.get(
    "/warehouses/{warehouse_id}/inventory",
    response_model=WarehouseInventory,
)
async def warehouse_inventory(
    warehouse_id: UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    inventory = await get_warehouse_inventory(
        warehouse_id=warehouse_id,
        order_limit=limit,
        order_offset=offset,
    )
    if inventory is None:
        raise HTTPException(status_code=404, detail="Warehouse not found.")
    return inventory
