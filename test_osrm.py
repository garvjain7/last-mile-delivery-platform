
import asyncio

from app.services.osrm_client import osrm_client

from app.core.config import settings

print("OSRM URL being used:", repr(settings.OSRM_URL))


async def main():
    coordinates = [
        (81.508, 21.1572),  # Location A
        (81.5174, 21.153),  # Location B
        (81.525, 21.160),   # Location C
    ]

    result = await osrm_client.get_distance_matrix(coordinates)

    print("Distance matrix (metres):")
    for row in result["distances"]:
        print(row)

    print("\nDuration matrix (seconds):")
    for row in result["durations"]:
        print(row)


if __name__ == "__main__":
    asyncio.run(main())
