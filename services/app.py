"""One-command local process supervisor for the platform services.

Each API and worker remains a separate operating-system process, preserving
the service boundaries used by the deployed platform. The simulator is an
external black-box client and is intentionally not part of this supervisor.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ROOT_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env")

logger = logging.getLogger("platform-supervisor")
PYTHON_WATCH_ROOTS = (ROOT_DIR / "services", ROOT_DIR / "db_models", ROOT_DIR / "streaming")


@dataclass(frozen=True)
class ServiceProcess:
    name: str
    command: tuple[str, ...]
    environment: dict[str, str]


class PortUnavailableError(RuntimeError):
    """A local service cannot bind because another process owns its port."""


def _port(name: str, default: int) -> int:
    raw_value = os.getenv(name, str(default))
    try:
        value = int(raw_value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid TCP port.") from exc
    if not 1 <= value <= 65535:
        raise ValueError(f"{name} must be between 1 and 65535.")
    return value


def _service_processes() -> list[ServiceProcess]:
    host = os.getenv("UNIFIED_HOST", "127.0.0.1").strip()
    if not host:
        raise ValueError("UNIFIED_HOST cannot be empty.")

    core_port = _port("CORE_API_PORT", 8000)
    control_tower_port = _port("CONTROL_TOWER_PORT", 8001)
    gateway_port = _port("DRIVER_GATEWAY_PORT", 8002)
    ports = (core_port, control_tower_port, gateway_port)
    if len(set(ports)) != len(ports):
        raise ValueError("CORE_API_PORT, CONTROL_TOWER_PORT, and DRIVER_GATEWAY_PORT must be distinct.")

    public_origin = os.getenv("UNIFIED_PUBLIC_ORIGIN", f"http://localhost:{core_port}").rstrip("/")
    core_internal_url = f"http://127.0.0.1:{core_port}"
    control_tower_internal_url = f"http://127.0.0.1:{control_tower_port}"
    gateway_internal_url = f"http://127.0.0.1:{gateway_port}"

    core_environment = os.environ.copy()
    core_environment.update({
        "PUBLIC_BASE_URL": public_origin,
        "CONTROL_TOWER_API_URL": control_tower_internal_url,
        "CONTROL_TOWER_WS_URL": f"ws://127.0.0.1:{control_tower_port}/ws/fleet",
        "DRIVER_GATEWAY_URL": gateway_internal_url,
    })

    control_tower_environment = os.environ.copy()
    control_tower_environment["CONTROL_TOWER_ALLOWED_ORIGINS"] = ",".join(sorted({
        public_origin,
        f"http://localhost:{core_port}",
        f"http://127.0.0.1:{core_port}",
    }))

    gateway_environment = os.environ.copy()
    gateway_environment["CORE_API_URL"] = core_internal_url

    python = sys.executable
    # Uvicorn's Windows reloader can interrupt a supervised process and trigger
    # the intentional all-services shutdown when it restarts a worker.
    return [
        ServiceProcess(
            "core-api",
            (python, "-m", "uvicorn", "services.core_api.app.main:app", "--host", host, "--port", str(core_port)),
            core_environment,
        ),
        ServiceProcess(
            "control-tower",
            (python, "-m", "uvicorn", "services.control_tower.app.main:app", "--host", host, "--port", str(control_tower_port)),
            control_tower_environment,
        ),
        ServiceProcess(
            "driver-gateway",
            (python, "-m", "uvicorn", "services.driver_gateway.app.main:app", "--host", host, "--port", str(gateway_port)),
            gateway_environment,
        ),
        ServiceProcess(
            "routing-worker",
            (python, "-m", "services.routing_worker.app.main"),
            os.environ.copy(),
        ),
    ]


def _ensure_service_ports_available(services: list[ServiceProcess]) -> None:
    port_settings = {
        "core-api": "CORE_API_PORT",
        "control-tower": "CONTROL_TOWER_PORT",
        "driver-gateway": "DRIVER_GATEWAY_PORT",
    }
    for service in services:
        if "uvicorn" not in service.command:
            continue
        host = service.command[service.command.index("--host") + 1]
        port = int(service.command[service.command.index("--port") + 1])
        try:
            family, socket_type, protocol, _, address = socket.getaddrinfo(
                host, port, type=socket.SOCK_STREAM
            )[0]
            with socket.socket(family, socket_type, protocol) as probe:
                if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                probe.bind(address)
        except OSError as exc:
            setting = port_settings[service.name]
            raise PortUnavailableError(
                f"Cannot start {service.name}: {host}:{port} is already in use. "
                f"Stop the existing listener or choose a different {setting}."
            ) from exc


async def _forward_output(name: str, stream: asyncio.StreamReader) -> None:
    while line := await stream.readline():
        message = line.decode("utf-8", errors="replace").rstrip()
        if message:
            print(f"[{name}] {message}", flush=True)


def _request_stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


async def _stop_processes(processes: dict[str, asyncio.subprocess.Process]) -> None:
    for process in processes.values():
        _request_stop(process)

    pending = [process.wait() for process in processes.values() if process.returncode is None]
    if not pending:
        return

    try:
        await asyncio.wait_for(asyncio.gather(*pending), timeout=10)
    except asyncio.TimeoutError:
        for process in processes.values():
            if process.returncode is None:
                process.kill()
        await asyncio.gather(*(
            process.wait() for process in processes.values()
        ), return_exceptions=True)


def _python_source_signature() -> tuple[tuple[str, int, int], ...]:
    signature = []
    for root in PYTHON_WATCH_ROOTS:
        for path in root.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            stat = path.stat()
            signature.append((str(path.relative_to(ROOT_DIR)), stat.st_mtime_ns, stat.st_size))
    return tuple(sorted(signature))


async def _wait_for_python_change(initial_signature: tuple[tuple[str, int, int], ...]) -> None:
    while True:
        await asyncio.sleep(0.75)
        if _python_source_signature() != initial_signature:
            return


async def _run_once() -> tuple[int, bool]:
    services = _service_processes()
    processes: dict[str, asyncio.subprocess.Process] = {}
    output_tasks: list[asyncio.Task] = []
    wait_tasks: dict[asyncio.Task, str] = {}
    watcher_task: asyncio.Task | None = None

    logger.info("Starting four platform services as separate processes.")
    try:
        _ensure_service_ports_available(services)
        for service in services:
            creation_options = {}
            if os.name == "nt":
                creation_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            process = await asyncio.create_subprocess_exec(
                *service.command,
                cwd=ROOT_DIR,
                env=service.environment,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                **creation_options,
            )
            processes[service.name] = process
            assert process.stdout is not None
            output_tasks.append(asyncio.create_task(_forward_output(service.name, process.stdout)))
            wait_tasks[asyncio.create_task(process.wait())] = service.name
            logger.info("Started %s (pid=%s).", service.name, process.pid)

        watcher_task = asyncio.create_task(_wait_for_python_change(_python_source_signature()))
        done, _ = await asyncio.wait(
            {*wait_tasks, watcher_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        finished_services = done.intersection(wait_tasks)
        if watcher_task in done and not finished_services:
            logger.info("Python source changed; restarting all platform services.")
            return 0, True
        finished = min(finished_services, key=lambda task: task.result() or 0)
        service_name = wait_tasks[finished]
        return_code = finished.result()
        logger.error("%s exited unexpectedly with code %s; stopping the remaining services.", service_name, return_code)
        return return_code or 1, False
    except asyncio.CancelledError:
        raise
    except PortUnavailableError as exc:
        logger.error("%s", exc)
        return 1, False
    except Exception:
        logger.exception("Could not start or supervise the platform services.")
        return 1, False
    finally:
        if watcher_task is not None and not watcher_task.done():
            watcher_task.cancel()
        await _stop_processes(processes)
        for task in wait_tasks:
            if not task.done():
                task.cancel()
        if output_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*output_tasks, return_exceptions=True),
                    timeout=3,
                )
            except asyncio.TimeoutError:
                for task in output_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*output_tasks, return_exceptions=True)
        await asyncio.gather(*wait_tasks, *((watcher_task,) if watcher_task else ()), return_exceptions=True)
        logger.info("All platform services stopped.")


async def run() -> int:
    while True:
        exit_code, restart = await _run_once()
        if not restart:
            return exit_code


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
    try:
        exit_code = asyncio.run(run())
    except KeyboardInterrupt:
        exit_code = 0
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
