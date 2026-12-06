"""Async OSRM table client for route-planning travel matrices."""

import math
from typing import Any

import httpx

from services.routing_worker.app.config import config


class OSRMClient:
    """Fetch duration and distance matrices using OSRM's Table service."""

    def __init__(self) -> None:
        self.base_url = config.osrm_url.rstrip("/")
        self.timeout = httpx.Timeout(connect=3.0, read=20.0, write=5.0, pool=5.0)

    async def get_table_matrix(self, coordinates: list[tuple[float, float]]) -> dict[str, Any]:
        if not coordinates:
            raise ValueError("At least one coordinate is required for an OSRM matrix.")
        path = ";".join(f"{longitude},{latitude}" for longitude, latitude in coordinates)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.get(
                f"{self.base_url}/table/v1/driving/{path}",
                params={"annotations": "duration,distance"},
            )
            response.raise_for_status()
            try:
                body = response.json()
            except ValueError as exc:
                raise RuntimeError("OSRM returned invalid JSON for its table response.") from exc

        size = len(coordinates)
        durations = body.get("durations") if isinstance(body, dict) else None
        distances = body.get("distances") if isinstance(body, dict) else None
        if body.get("code") != "Ok" or not _valid_matrix(durations, size) or not _valid_matrix(distances, size):
            raise RuntimeError("OSRM did not return complete duration and distance matrices.")
        return {
            "durations": [[math.ceil(value) for value in row] for row in durations],
            "distances": [[math.ceil(value) for value in row] for row in distances],
        }


def _valid_matrix(value: Any, size: int) -> bool:
    return (
        isinstance(value, list) and len(value) == size
        and all(
            isinstance(row, list) and len(row) == size
            and all(isinstance(cell, (int, float)) and math.isfinite(cell) and cell >= 0 for cell in row)
            for row in value
        )
    )
