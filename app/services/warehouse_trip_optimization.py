from uuid import UUID

from app.services.global_trip_optimization import (
    optimize_prepared_trip_plan,
)
from app.services.routing_preparation import prepare_warehouse_trip_inputs


async def preview_warehouse_trip_optimization(warehouse_id: UUID) -> dict:
    """Preview every pending order at one warehouse using sequential trips."""
    prepared = await prepare_warehouse_trip_inputs(warehouse_id)
    result = await optimize_prepared_trip_plan(prepared)
    counts = dict(result["counts"])
    counts["eligible_vehicles"] = prepared["counts"]["eligible_vehicles"]
    counts["assigned_orders"] = sum(
        len(trip["order_ids"]) for trip in result["trips"]
    )
    result["counts"] = counts
    result["warehouse_id"] = str(warehouse_id)
    return result
