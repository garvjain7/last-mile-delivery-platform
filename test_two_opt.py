
import asyncio

from app.services.osrm_client import osrm_client
from app.services.two_opt import (
    calculate_route_distance,
    two_opt,
)


async def main():
    # Format: (longitude, latitude)
    coordinates = [
        (81.5080, 21.1572),  # 0: Warehouse
        (81.5174, 21.1530),  # 1: Stop A
        (81.5250, 21.1600),  # 2: Stop B
        (81.4900, 21.1700),  # 3: Stop C
        (81.5300, 21.1800),  # 4: Stop D
        (81.5000, 21.1400),  # 5: Stop E
    ]

    result = await osrm_client.get_distance_matrix(coordinates)
    matrix = result["distances"]

    # Deliberately mixed stop order for testing.
    initial_route = [0, 3, 1, 4, 2, 5, 0]

    initial_distance = calculate_route_distance(
        initial_route, matrix
    )

    optimized_route = two_opt(initial_route, matrix)

    optimized_distance = calculate_route_distance(
        optimized_route, matrix
    )

    saved = initial_distance - optimized_distance
    improvement = (
        saved / initial_distance * 100
        if initial_distance > 0 else 0
    )

    print("Initial route:", initial_route)
    print(f"Initial distance: {initial_distance / 1000:.2f} km")

    print("\nOptimized route:", optimized_route)
    print(f"Optimized distance: {optimized_distance / 1000:.2f} km")

    print(f"\nDistance saved: {saved / 1000:.2f} km")
    print(f"Improvement: {improvement:.2f}%")


if __name__ == "__main__":
    asyncio.run(main())
