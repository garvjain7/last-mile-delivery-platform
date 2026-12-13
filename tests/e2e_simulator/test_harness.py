"""Fast tests for simulator safety and reporting; no platform services are used."""

from __future__ import annotations

import asyncio
import struct
import zlib

import httpx
import pytest

from tests.e2e_simulator.client import ApiClient, RequestTiming, percentile
from tests.e2e_simulator.config import Settings
from tests.e2e_simulator.images import png_bytes


def test_generated_proof_is_a_valid_png_with_distinct_payloads():
    first = png_bytes(1)
    second = png_bytes(2)
    assert first.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", first[16:24]) == (32, 32)
    assert first != second

    offset = 8
    compressed = bytearray()
    while offset < len(first):
        length = struct.unpack(">I", first[offset:offset + 4])[0]
        kind = first[offset + 4:offset + 8]
        data = first[offset + 8:offset + 8 + length]
        checksum = struct.unpack(">I", first[offset + 8 + length:offset + 12 + length])[0]
        assert checksum == zlib.crc32(kind + data) & 0xFFFFFFFF
        if kind == b"IDAT":
            compressed.extend(data)
        offset += 12 + length
    assert len(zlib.decompress(compressed)) == 32 * (1 + 32 * 3)


def test_latency_percentiles_use_ordered_samples():
    assert percentile([9, 1, 5, 3], 0.50) == 5
    assert percentile([9, 1, 5, 3], 0.95) == 9
    assert percentile([], 0.95) is None


def test_api_timing_redacts_public_tracking_code():
    timings: list[RequestTiming] = []

    async def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "Delivered"})

    async def call():
        client = ApiClient(
            "https://example.test", "https://example.test", 2, timings, "customer",
            transport=httpx.MockTransport(reply),
        )
        try:
            await client.request("GET", "/api/track/ABCDEFGHIJ", expected=200)
        finally:
            await client.close()

    asyncio.run(call())
    assert len(timings) == 1
    assert timings[0].path == "/api/track/<tracking-code>"
    assert timings[0].status_code == 200
    assert timings[0].elapsed_ms >= 0


def test_full_run_fails_closed_without_explicit_testing_environment(monkeypatch):
    monkeypatch.setenv("E2E_CORE_API_URL", "http://127.0.0.1:8000")
    monkeypatch.delenv("E2E_ENVIRONMENT", raising=False)
    settings = Settings.from_environment()
    with pytest.raises(ValueError, match="E2E_ENVIRONMENT=testing"):
        settings.validate_full_run()
