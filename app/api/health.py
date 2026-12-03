
from fastapi import APIRouter, HTTPException
from sqlalchemy import text
from redis.asyncio import Redis
import asyncio
import logging
import shutil
import subprocess
import sys
from pathlib import Path
import httpx

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.services.osrm_client import osrm_client
from app.services.vroom_client import (
    VroomTimeoutError,
    run_vroom,
)

router = APIRouter(tags=["Health"])
logger = logging.getLogger(__name__)


@router.get("/health")
async def health():
    return {"status": "healthy"}


@router.get("/health/database")
async def database_health():
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))

        return {"status": "healthy", "database": "connected"}

    except Exception:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "unhealthy",
                "database": "disconnected",
            },
        )


@router.get("/health/redis")
async def redis_health():
    client = Redis.from_url(
        settings.REDIS_URL,
        socket_connect_timeout=3,
        socket_timeout=3,
    )

    try:
        await client.ping()
        return {"status": "healthy", "redis": "connected"}

    except Exception:
        raise HTTPException(
            status_code=503,
            detail={"status": "unhealthy", "redis": "disconnected"},
        )

    finally:
        await client.aclose()




@router.get("/health/routing-engine")
async def routing_engine_health():
    results = {}

    # Check local OSRM bridge
    bridge_url = (
        f"http://{settings.VROOM_OSRM_HOST}:"
        f"{settings.VROOM_OSRM_PORT}/health"
    )

    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(bridge_url)

        results["osrm_bridge"] = (
            "reachable" if response.status_code == 200
            else "unhealthy"
        )
    except httpx.HTTPError:
        results["osrm_bridge"] = "unavailable"

    if sys.platform == "win32":
        wsl_executable = shutil.which("wsl.exe")
        if wsl_executable is None:
            results["vroom"] = "not_found"
        else:
            command = [
                wsl_executable,
                "--exec",
                settings.VROOM_WSL_BINARY_PATH,
                "--version",
            ]
            try:
                completed = await asyncio.to_thread(
                    subprocess.run,
                    command,
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                    check=False,
                )
                if completed.returncode == 0:
                    results["vroom"] = (
                        completed.stdout.strip()
                        or completed.stderr.strip()
                    )
                else:
                    results["vroom"] = "unhealthy"
                    logger.warning(
                        "WSL VROOM version check failed."
                    )
            except subprocess.TimeoutExpired:
                results["vroom"] = "unavailable"
                logger.warning("WSL VROOM version check timed out")
            except FileNotFoundError:
                results["vroom"] = "not_found"
            except OSError:
                results["vroom"] = "unavailable"
                logger.warning("Could not run WSL VROOM version check.")
            except Exception:
                results["vroom"] = "unavailable"
                logger.warning("Unexpected error checking WSL VROOM.")
    else:
        binary_path = Path(settings.VROOM_BINARY_PATH)
        command = (
            [str(binary_path), "--version"]
            if binary_path.is_file()
            else None
        )

        if command is None:
            results["vroom"] = "not_found"
        else:
            try:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )

                stdout, stderr = await asyncio.wait_for(
                    process.communicate(),
                    timeout=3.0,
                )
                if process.returncode == 0:
                    results["vroom"] = (
                        stdout.decode().strip()
                        or stderr.decode().strip()
                    )
                else:
                    results["vroom"] = "unhealthy"

            except (OSError, asyncio.TimeoutError):
                results["vroom"] = "unavailable"

    healthy = (
        results.get("osrm_bridge") == "reachable"
        and isinstance(results.get("vroom"), str)
        and results["vroom"].startswith("vroom ")
    )

    if not healthy:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "unhealthy",
                "services": results,
            },
        )

    return {
        "status": "healthy",
        "services": results,
    }


ROUTING_HEALTH_PROBE = {
    "vehicles": [{
        "id": 1,
        "start": [13.388860, 52.517037],
        "end": [13.388860, 52.517037],
    }],
    "jobs": [{
        "id": 1,
        "location": [13.397634, 52.529407],
    }],
}


@router.get("/health/routing-engine/diagnostic")
async def routing_engine_diagnostic():
    """Run synthetic routing checks separately from routine health polling."""
    errors = {}
    try:
        basic_health = await routing_engine_health()
        services = dict(basic_health["services"])
    except HTTPException as exc:
        services = dict(exc.detail.get("services", {}))

    if services.get("osrm_bridge") != "reachable":
        errors["osrm_bridge"] = "The OSRM bridge did not respond successfully."

    try:
        await osrm_client.check_connectivity(timeout_seconds=3.0)
        services["osrm_upstream"] = "reachable"
    except httpx.TimeoutException:
        services["osrm_upstream"] = "timeout"
        errors["osrm_upstream"] = "Direct OSRM connectivity check timed out."
    except Exception:
        services["osrm_upstream"] = "unavailable"
        errors["osrm_upstream"] = "Direct OSRM connectivity check failed."

    vroom_version = services.get("vroom")
    if not (
        isinstance(vroom_version, str)
        and vroom_version.startswith("vroom ")
    ):
        errors["vroom"] = "The VROOM binary is unavailable."
        services["vroom_routing"] = "not_run"
        errors["vroom_routing"] = (
            "The VROOM binary is unavailable; routing probe was skipped."
        )
    else:
        try:
            execution = await run_vroom(
                ROUTING_HEALTH_PROBE,
                timeout_seconds=5,
            )
            result = execution.get("result", {})
            routes = result.get("routes", []) if isinstance(result, dict) else []
            job_was_routed = any(
                step.get("type") == "job" and step.get("id") == 1
                for route in routes
                for step in route.get("steps", [])
            )
            if not job_was_routed:
                raise ValueError("Synthetic job was not routed.")
            services["vroom_routing"] = "connected"
        except VroomTimeoutError:
            services["vroom_routing"] = "timeout"
            errors["vroom_routing"] = "Synthetic VROOM routing probe timed out."
        except Exception:
            services["vroom_routing"] = "failed"
            errors["vroom_routing"] = "Synthetic VROOM routing probe failed."

    healthy = (
        services.get("osrm_bridge") == "reachable"
        and isinstance(vroom_version, str)
        and vroom_version.startswith("vroom ")
        and services.get("osrm_upstream") == "reachable"
        and services.get("vroom_routing") == "connected"
    )
    response = {
        "status": "healthy" if healthy else "unhealthy",
        "services": services,
    }
    if errors:
        response["errors"] = errors
    if not healthy:
        raise HTTPException(status_code=503, detail=response)
    return response

