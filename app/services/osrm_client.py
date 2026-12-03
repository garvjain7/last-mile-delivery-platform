
import hashlib
import time

import httpx

from app.core.config import settings
from app.core.redis import get_cached_data, set_cached_data


class OSRMClient:
    def __init__(self):
        self.base_url = settings.OSRM_URL.rstrip("/")

    async def check_connectivity(self, timeout_seconds: float = 3.0) -> None:
        """Check OSRM directly, without consulting or updating the Redis cache."""
        coordinates = "13.388860,52.517037;13.397634,52.529407"
        url = f"{self.base_url}/table/v1/driving/{coordinates}"

        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.get(
                url,
                params={"annotations": "distance,duration"},
            )
            response.raise_for_status()
            data = response.json()

        if (
            data.get("code") != "Ok"
            or not data.get("distances")
            or not data.get("durations")
        ):
            raise RuntimeError("OSRM connectivity probe failed.")

    async def get_distance_matrix(
        self,
        coordinates: list[tuple[float, float]],
    ) -> dict:
        """
        Returns road distance (metres) and duration (seconds).
        Uses Redis to cache repeated OSRM matrix requests.
        Measures Redis lookup, OSRM request, and total retrieval time.
        Coordinates use (longitude, latitude).
        """

        total_start = time.perf_counter()

        if len(coordinates) < 2:
            raise ValueError("At least two coordinates are required.")

        coordinate_string = ";".join(
            f"{longitude},{latitude}"
            for longitude, latitude in coordinates
        )

        # Create a unique cache key for these coordinates.
        cache_input = f"{self.base_url}|driving|{coordinate_string}"
        cache_hash = hashlib.sha256(
            cache_input.encode("utf-8")
        ).hexdigest()

        cache_key = f"osrm:matrix:{cache_hash}"

        # Check Redis first.
        redis_start = time.perf_counter()

        try:
            cached_data = await get_cached_data(cache_key)

            redis_lookup_time = time.perf_counter() - redis_start
            print(
                f"Redis lookup time: "
                f"{redis_lookup_time:.6f} seconds"
            )

            if cached_data is not None:
                print("OSRM cache HIT")

                total_time = time.perf_counter() - total_start
                print(
                    f"Total matrix retrieval time (CACHE HIT): "
                    f"{total_time:.6f} seconds"
                )

                return cached_data

        except Exception as exc:
            redis_lookup_time = time.perf_counter() - redis_start
            print(f"Redis cache read failed: {exc}")
            print(
                f"Redis lookup time: "
                f"{redis_lookup_time:.6f} seconds"
            )

        print("OSRM cache MISS - requesting OSRM")

        # Fetch matrices from OSRM.
        url = f"{self.base_url}/table/v1/driving/{coordinate_string}"
        params = {"annotations": "distance,duration"}

        osrm_start = time.perf_counter()

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, params=params)
            response.raise_for_status()
            data = response.json()

        osrm_time = time.perf_counter() - osrm_start
        print(f"OSRM API request time: {osrm_time:.6f} seconds")

        if data.get("code") != "Ok":
            raise RuntimeError(
                f"OSRM returned an error: {data.get('code')}"
            )

        distances = data["distances"]
        durations = data["durations"]

        if any(
            value is None
            for matrix in (distances, durations)
            for row in matrix
            for value in row
        ):
            raise ValueError(
                "OSRM returned unreachable location pairs. "
                "Check the coordinates before optimizing."
            )

        result = {
            "distances": distances,
            "durations": durations,
        }

        # Save the valid response in Redis for one hour.
        try:
            await set_cached_data(cache_key, result, ttl=3600)
            print("OSRM matrix saved in Redis cache")
        except Exception as exc:
            print(f"Redis cache write failed: {exc}")

        total_time = time.perf_counter() - total_start
        print(
            f"Total matrix retrieval time (CACHE MISS): "
            f"{total_time:.6f} seconds"
        )

        return result


osrm_client = OSRMClient()
