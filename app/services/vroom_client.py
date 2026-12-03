import asyncio
import json
import os
import shutil
import subprocess
from time import perf_counter

from app.core.config import settings


class VroomTimeoutError(RuntimeError):
    """Raised when a VROOM process exceeds its execution timeout."""


VROOM_WSL_PATH = settings.VROOM_WSL_BINARY_PATH


async def run_vroom(
    input_data: dict,
    timeout_seconds: int = 120,
) -> dict:
    """Run VROOM and return its JSON result and execution time."""
    if os.name == "nt":
        wsl_path = shutil.which("wsl.exe")
        if wsl_path is None:
            raise RuntimeError("WSL executable not found: wsl.exe")
        command = [
            wsl_path,
            "--exec",
            settings.VROOM_WSL_BINARY_PATH,
            "--router",
            "osrm",
            "--host",
            settings.VROOM_OSRM_HOST,
            "--port",
            str(settings.VROOM_OSRM_PORT),
        ]
    else:
        binary_path = shutil.which(settings.VROOM_WSL_BINARY_PATH)
        if binary_path is None:
            raise RuntimeError(
                "VROOM executable not found: "
                f"{settings.VROOM_WSL_BINARY_PATH}. Set VROOM_WSL_BINARY_PATH to "
                "the installed executable or add it to PATH."
            )
        command = [
            binary_path,
            "--router",
            "osrm",
            "--host",
            settings.VROOM_OSRM_HOST,
            "--port",
            str(settings.VROOM_OSRM_PORT),
        ]

    input_bytes = json.dumps(input_data).encode("utf-8")
    started_at = perf_counter()
    if os.name == "nt":
        try:
            process = await asyncio.to_thread(
                subprocess.run,
                command,
                input=input_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise VroomTimeoutError("VROOM execution timed out.") from exc
        except OSError as exc:
            raise RuntimeError(f"Could not start VROOM: {exc}") from exc
        stdout, stderr = process.stdout, process.stderr
        returncode = process.returncode
    else:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(input=input_bytes),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            process.kill()
            await process.communicate()
            raise VroomTimeoutError("VROOM execution timed out.") from exc
        returncode = process.returncode

    runtime_seconds = perf_counter() - started_at

    if returncode != 0:
        error_message = stderr.decode(
            "utf-8",
            errors="replace",
        ).strip()
        if not error_message and stdout:
            try:
                error_result = json.loads(stdout.decode("utf-8"))
            except json.JSONDecodeError:
                error_message = stdout.decode(
                    "utf-8",
                    errors="replace",
                ).strip()
            else:
                error_message = (
                    str(error_result.get("error", error_result))
                    if isinstance(error_result, dict)
                    else str(error_result)
                )
        raise RuntimeError(
            f"VROOM failed: {error_message or 'Unknown error'}"
        )

    try:
        result = json.loads(stdout.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "VROOM returned invalid JSON output."
        ) from exc

    if result.get("code") != 0:
        raise RuntimeError(f"VROOM returned error: {result}")

    return {
        "result": result,
        "runtime_seconds": round(runtime_seconds, 6),
    }
