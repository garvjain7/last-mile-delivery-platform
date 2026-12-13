"""HTTP client that records timing without retaining sensitive payloads."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
import re

import httpx


@dataclass
class RequestTiming:
    method: str
    path: str
    status_code: int | None
    elapsed_ms: float
    error_kind: str | None = None


class ApiClient:
    def __init__(self, base_url: str, origin: str, timeout_s: float, timings: list[RequestTiming], actor: str, transport=None):
        self.base_url = base_url.rstrip("/")
        self.origin = origin.rstrip("/")
        self.actor = actor
        self.timings = timings
        self.http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 5.0)),
            follow_redirects=False,
            transport=transport,
        )

    async def close(self) -> None:
        await self.http.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: Any = None,
        files: Any = None,
        headers: dict[str, str] | None = None,
        expected: int | tuple[int, ...] | None = None,
    ) -> httpx.Response:
        request_headers = dict(headers or {})
        request_headers.setdefault("Origin", self.origin)
        if json_body is not None:
            request_headers.setdefault("Content-Type", "application/json")
        started = time.perf_counter_ns()
        status_code = None
        error_kind = None
        try:
            response = await self.http.request(
                method, path, json=json_body, data=data, files=files,
                headers=request_headers,
            )
            status_code = response.status_code
        except httpx.TimeoutException:
            error_kind = "timeout"
            raise
        except httpx.RequestError as exc:
            error_kind = type(exc).__name__
            raise
        finally:
            elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
            safe_path = path.split("?", 1)[0]
            safe_path = re.sub(r"(/api/track/)[A-Z]{10}(?=$|/)", r"\1<tracking-code>", safe_path)
            safe_path = re.sub(
                r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)",
                "/{uuid}", safe_path,
            )
            self.timings.append(RequestTiming(
                method=method.upper(), path=safe_path,
                status_code=status_code, elapsed_ms=round(elapsed_ms, 3), error_kind=error_kind,
            ))
        if expected is not None:
            accepted = (expected,) if isinstance(expected, int) else expected
            if response.status_code not in accepted:
                detail = f"{method.upper()} {path.split('?', 1)[0]} returned HTTP {response.status_code}; expected {accepted}."
                raise AssertionError(detail)
        return response

    async def json(
        self, method: str, path: str, *, json_body: Any = None,
        headers: dict[str, str] | None = None, expected: int | tuple[int, ...] | None = None,
    ) -> dict | list:
        response = await self.request(method, path, json_body=json_body, headers=headers, expected=expected)
        try:
            return response.json()
        except ValueError as exc:
            raise AssertionError(f"{method.upper()} {path.split('?', 1)[0]} returned non-JSON content.") from exc


def percentile(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int((len(ordered) - 1) * quantile + 0.999999)))
    return round(ordered[index], 3)
