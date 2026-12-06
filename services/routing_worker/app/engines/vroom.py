"""Async VROOM client and strict checks for route responses."""

import math
from typing import Any

import httpx

from services.routing_worker.app.config import config


class VROOMClient:
    def __init__(self) -> None:
        self.base_url = config.vroom_url.rstrip("/")
        self.timeout = httpx.Timeout(connect=3.0, read=30.0, write=10.0, pool=5.0)

    async def solve_cvrptw(self, problem_payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(self.base_url, json=problem_payload)
            response.raise_for_status()
            try:
                body = response.json()
            except ValueError as exc:
                raise RuntimeError("VROOM returned invalid JSON.") from exc
        return parse_vroom_solution(body)


def parse_vroom_solution(response_json: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(response_json, dict) or response_json.get("code") != 0:
        detail = response_json.get("error", "unknown solver error") if isinstance(response_json, dict) else "invalid response"
        raise RuntimeError(f"VROOM could not solve the route: {detail}")
    routes = response_json.get("routes")
    unassigned = response_json.get("unassigned", [])
    if not isinstance(routes, list) or not isinstance(unassigned, list):
        raise RuntimeError("VROOM returned an invalid solution shape.")
    for route in routes:
        if not isinstance(route, dict) or not isinstance(route.get("steps"), list):
            raise RuntimeError("VROOM returned a route without a step list.")
        for step in route["steps"]:
            if not isinstance(step, dict):
                raise RuntimeError("VROOM returned an invalid route step.")
            for field in ("arrival", "distance"):
                value = step.get(field)
                if value is not None and (not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
                    raise RuntimeError(f"VROOM returned an invalid {field} value.")
    return response_json
