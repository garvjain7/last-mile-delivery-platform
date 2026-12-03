
import asyncio
from uuid import UUID

from app.services.routing_optimization import (
    preview_route_optimization,
)


async def main():
    warehouse_id = UUID(
        "10400000-0000-4000-8000-000000000003"
    )

    result = await preview_route_optimization(
        warehouse_id=warehouse_id,
        max_orders=10,
    )

    print("Status:", result["status"])
    print("Orders prepared:", result.get("jobs_prepared"))
    print("Initial distance (m):", result.get("initial_distance_metres"))
    print("Optimized distance (m):", result.get("optimized_distance_metres"))
    print("Distance saved (m):", result.get("distance_saved_metres"))
    print("Improvement (%):", result.get("improvement_percent"))
    print("Initial route:", result.get("initial_route"))
    print("Optimized route:", result.get("optimized_route"))


if __name__ == "__main__":
    asyncio.run(main())
