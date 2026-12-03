import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.core.config import Settings, settings
from app.services import vroom_client


class VroomClientConfigurationTests(unittest.IsolatedAsyncioTestCase):
    def test_default_wsl_binary_path_is_preserved(self):
        test_settings = Settings(
            DATABASE_URL="postgresql://test",
            _env_file=None,
        )
        self.assertEqual(
            test_settings.VROOM_WSL_BINARY_PATH,
            "/home/vidhi_bali/vroom/bin/vroom",
        )

    async def test_wsl_command_uses_custom_binary_host_and_port(self):
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"code": 0}).encode(),
            stderr=b"",
        )
        to_thread = AsyncMock(return_value=completed)
        with (
            patch.object(vroom_client, "os", SimpleNamespace(name="nt")),
            patch(
                "app.services.vroom_client.shutil.which",
                return_value="wsl.exe",
            ) as which,
            patch("app.services.vroom_client.asyncio.to_thread", new=to_thread),
            patch.object(settings, "VROOM_WSL_BINARY_PATH", "/opt/vroom/bin/vroom"),
            patch.object(settings, "VROOM_OSRM_HOST", "127.0.0.2"),
            patch.object(settings, "VROOM_OSRM_PORT", 5123),
        ):
            result = await vroom_client.run_vroom({"vehicles": [], "jobs": []})

        command = to_thread.await_args.args[1]
        self.assertEqual(
            command,
            [
                "wsl.exe",
                "--exec",
                "/opt/vroom/bin/vroom",
                "--router",
                "osrm",
                "--host",
                "127.0.0.2",
                "--port",
                "5123",
            ],
        )
        which.assert_called_once_with("wsl.exe")
        self.assertIs(to_thread.await_args.args[0], subprocess.run)
        self.assertEqual(
            to_thread.await_args.kwargs,
            {
                "input": b'{"vehicles": [], "jobs": []}',
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "timeout": 120,
                "check": False,
            },
        )
        self.assertEqual(result["result"], {"code": 0})

    async def test_linux_runs_configured_wsl_binary_directly(self):
        class FakeProcess:
            returncode = 0

            async def communicate(self, input=None):
                self.input = input
                return json.dumps({"code": 0}).encode(), b""

        process = FakeProcess()
        create_process = AsyncMock(return_value=process)
        with (
            patch.object(vroom_client, "os", SimpleNamespace(name="posix")),
            patch(
                "app.services.vroom_client.shutil.which",
                return_value="/opt/vroom/bin/vroom",
            ) as which,
            patch(
                "app.services.vroom_client.asyncio.create_subprocess_exec",
                new=create_process,
            ),
            patch.object(settings, "VROOM_WSL_BINARY_PATH", "/opt/vroom/bin/vroom"),
            patch.object(settings, "VROOM_OSRM_HOST", "127.0.0.2"),
            patch.object(settings, "VROOM_OSRM_PORT", 5123),
        ):
            result = await vroom_client.run_vroom({"vehicles": [], "jobs": []})

        which.assert_called_once_with("/opt/vroom/bin/vroom")
        self.assertEqual(
            create_process.await_args.args,
            (
                "/opt/vroom/bin/vroom",
                "--router",
                "osrm",
                "--host",
                "127.0.0.2",
                "--port",
                "5123",
            ),
        )
        self.assertEqual(process.input, b'{"vehicles": [], "jobs": []}')
        self.assertEqual(result["result"], {"code": 0})

    async def test_linux_reports_missing_configured_binary(self):
        with (
            patch.object(vroom_client, "os", SimpleNamespace(name="posix")),
            patch("app.services.vroom_client.shutil.which", return_value=None),
            patch.object(settings, "VROOM_WSL_BINARY_PATH", "/missing/vroom"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "VROOM executable not found: /missing/vroom.*VROOM_WSL_BINARY_PATH",
            ):
                await vroom_client.run_vroom({})

    async def test_windows_timeout_remains_explicit(self):
        with (
            patch.object(vroom_client, "os", SimpleNamespace(name="nt")),
            patch("app.services.vroom_client.shutil.which", return_value="wsl.exe"),
            patch(
                "app.services.vroom_client.asyncio.to_thread",
                new=AsyncMock(side_effect=subprocess.TimeoutExpired("wsl.exe", 2)),
            ),
        ):
            with self.assertRaisesRegex(
                vroom_client.VroomTimeoutError, "VROOM execution timed out"
            ):
                await vroom_client.run_vroom({}, timeout_seconds=2)


if __name__ == "__main__":
    unittest.main()
