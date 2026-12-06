"""Redis-only live-state API and WebSocket process for the Control Tower."""

import asyncio
import logging
from contextlib import asynccontextmanager
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, HTTPException

from services.control_tower.app.consumers.route_consumer import run_route_consumer
from services.control_tower.app.consumers.stale_monitor import run_stale_monitor
from services.control_tower.app.consumers.telemetry_consumer import run_telemetry_consumer
from services.control_tower.app.websockets.router import router as fleet_router
from streaming.client import close_redis_client, get_redis_client

logger = logging.getLogger(__name__)


async def _supervise(app: FastAPI, name: str, worker: Callable[[Callable[[], None]], Awaitable[None]]) -> None:
    while True:
        app.state.worker_status[name] = "starting"

        def mark_ready() -> None:
            app.state.worker_status[name] = "running"

        try:
            await worker(mark_ready)
            if app.state.shutting_down:
                return
            raise RuntimeError("worker loop exited unexpectedly")
        except asyncio.CancelledError:
            raise
        except Exception:
            if app.state.shutting_down:
                return
            app.state.worker_status[name] = "retrying"
            logger.exception("Control Tower %s loop failed; restarting", name)
            await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    redis_client = await get_redis_client()
    await redis_client.ping()
    app.state.shutting_down = False
    app.state.worker_status = {"driver_events": "starting", "routes": "starting", "stale_monitor": "starting"}
    workers = {
        "driver_events": run_telemetry_consumer,
        "routes": run_route_consumer,
        "stale_monitor": run_stale_monitor,
    }
    app.state.worker_tasks = [
        asyncio.create_task(_supervise(app, name, worker), name=f"control-tower-{name}")
        for name, worker in workers.items()
    ]
    try:
        yield
    finally:
        app.state.shutting_down = True
        for task in app.state.worker_tasks:
            task.cancel()
        await asyncio.gather(*app.state.worker_tasks, return_exceptions=True)
        await close_redis_client()


app = FastAPI(title="Control Tower", version="2.0.0", lifespan=lifespan)
app.include_router(fleet_router)


@app.get("/health/live", include_in_schema=False)
async def health_live() -> dict[str, str]:
    return {"service": "control-tower", "status": "live"}


@app.get("/health/ready", include_in_schema=False)
async def health_ready() -> dict:
    redis_client = await get_redis_client()
    try:
        await redis_client.ping()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Redis is unavailable.") from exc
    worker_status = app.state.worker_status
    if any(status != "running" for status in worker_status.values()):
        raise HTTPException(status_code=503, detail={"status": "not_ready", "workers": worker_status})
    return {"service": "control-tower", "status": "ready", "workers": worker_status}
