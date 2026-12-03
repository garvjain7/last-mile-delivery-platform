import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.api import health
from app.core.config import settings
from app.services.vroom_client import VroomTimeoutError


class FakeHTTPResponse:
    status_code = 200


class FakeAsyncHTTPClient:
    last_url = None

    def __init__(self, timeout):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    async def get(self, url):
        type(self).last_url = url
        return FakeHTTPResponse()


def healthy_route_result():
    return {
        "result": {
            "routes": [{
                "steps": [{"type": "job", "id": 1}],
            }],
        },
        "runtime_seconds": 0.01,
    }


class RoutingEngineHealthTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_uses_configured_wsl_binary_host_and_port(self):
        completed = SimpleNamespace(
            returncode=0,
            stdout="vroom 1.15.0",
            stderr="",
        )
        to_thread = AsyncMock(return_value=completed)
        with (
            patch("app.api.health.sys.platform", "win32"),
            patch("app.api.health.shutil.which", return_value="wsl.exe"),
            patch("app.api.health.httpx.AsyncClient", FakeAsyncHTTPClient),
            patch("app.api.health.asyncio.to_thread", new=to_thread),
            patch.object(settings, "VROOM_WSL_BINARY_PATH", "/custom/vroom"),
            patch.object(settings, "VROOM_OSRM_HOST", "127.0.0.2"),
            patch.object(settings, "VROOM_OSRM_PORT", 5123),
        ):
            result = await health.routing_engine_health()

        self.assertEqual(
            FakeAsyncHTTPClient.last_url,
            "http://127.0.0.2:5123/health",
        )
        self.assertEqual(
            to_thread.await_args.args[1],
            ["wsl.exe", "--exec", "/custom/vroom", "--version"],
        )
        self.assertEqual(result["services"]["vroom"], "vroom 1.15.0")

    async def test_diagnostic_reports_successful_routing_probe(self):
        with (
            patch(
                "app.api.health.routing_engine_health",
                new=AsyncMock(return_value={
                    "status": "healthy",
                    "services": {
                        "osrm_bridge": "reachable",
                        "vroom": "vroom 1.15.0",
                    },
                }),
            ),
            patch(
                "app.api.health.osrm_client.check_connectivity",
                new=AsyncMock(),
            ),
            patch(
                "app.api.health.run_vroom",
                new=AsyncMock(return_value=healthy_route_result()),
            ) as run_vroom,
        ):
            result = await health.routing_engine_diagnostic()

        self.assertEqual(result["status"], "healthy")
        self.assertEqual(result["services"]["osrm_upstream"], "reachable")
        self.assertEqual(result["services"]["vroom_routing"], "connected")
        self.assertEqual(run_vroom.await_args.kwargs["timeout_seconds"], 5)

    async def test_unavailable_vroom_skips_probe_and_fails_health(self):
        with (
            patch(
                "app.api.health.routing_engine_health",
                new=AsyncMock(side_effect=HTTPException(
                    status_code=503,
                    detail={
                        "services": {
                            "osrm_bridge": "reachable",
                            "vroom": "not_found",
                        }
                    },
                )),
            ),
            patch(
                "app.api.health.osrm_client.check_connectivity",
                new=AsyncMock(),
            ),
            patch(
                "app.api.health.run_vroom",
                new=AsyncMock(),
            ) as run_vroom,
        ):
            with self.assertRaises(HTTPException) as raised:
                await health.routing_engine_diagnostic()

        run_vroom.assert_not_awaited()
        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail["services"]["vroom_routing"],
            "not_run",
        )

    async def test_bridge_failure_prevents_healthy_diagnostic_status(self):
        with (
            patch(
                "app.api.health.routing_engine_health",
                new=AsyncMock(side_effect=HTTPException(
                    status_code=503,
                    detail={
                        "services": {
                            "osrm_bridge": "unavailable",
                            "vroom": "vroom 1.15.0",
                        }
                    },
                )),
            ),
            patch(
                "app.api.health.osrm_client.check_connectivity",
                new=AsyncMock(),
            ),
            patch(
                "app.api.health.run_vroom",
                new=AsyncMock(return_value=healthy_route_result()),
            ),
        ):
            with self.assertRaises(HTTPException) as raised:
                await health.routing_engine_diagnostic()

        self.assertEqual(
            raised.exception.detail["services"]["osrm_bridge"],
            "unavailable",
        )
        self.assertEqual(raised.exception.detail["status"], "unhealthy")

    async def test_routing_probe_failure_and_timeout_are_reported(self):
        for error, expected_status in (
            (RuntimeError("synthetic failure"), "failed"),
            (VroomTimeoutError("timeout"), "timeout"),
        ):
            with self.subTest(expected_status=expected_status):
                with (
                    patch(
                        "app.api.health.routing_engine_health",
                        new=AsyncMock(return_value={
                            "status": "healthy",
                            "services": {
                                "osrm_bridge": "reachable",
                                "vroom": "vroom 1.15.0",
                            },
                        }),
                    ),
                    patch(
                        "app.api.health.osrm_client.check_connectivity",
                        new=AsyncMock(),
                    ),
                    patch(
                        "app.api.health.run_vroom",
                        new=AsyncMock(side_effect=error),
                    ),
                ):
                    with self.assertRaises(HTTPException) as raised:
                        await health.routing_engine_diagnostic()

                self.assertEqual(
                    raised.exception.detail["services"]["vroom_routing"],
                    expected_status,
                )
                self.assertNotIn(
                    "synthetic failure",
                    str(raised.exception.detail),
                )


if __name__ == "__main__":
    unittest.main()
