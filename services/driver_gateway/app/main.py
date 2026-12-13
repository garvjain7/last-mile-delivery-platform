# THE SECURE DMZ EDGE — COMPLETELY DECOUPLED FROM POSTGRES
# FastAPI application entrypoint for Driver Gateway service.

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from services.driver_gateway.app.config import config
from services.driver_gateway.app.ingestion.router import router as ingestion_router
from services.driver_gateway.app.storage.minio_client import storage
from streaming.client import get_redis_client

@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        yield
    finally:
        await asyncio.to_thread(storage.close)


app = FastAPI(title="Driver Gateway API", version="1.0.0", lifespan=lifespan)
@app.get("/", include_in_schema=False)
async def driver_app_page():
    if not config.core_api_url:
        raise HTTPException(status_code=503, detail="Unified login is not configured.")
    return RedirectResponse(f"{config.core_api_url.rstrip('/')}/login", status_code=307)

app.include_router(ingestion_router, prefix="/driver", tags=["Driver Ingestion"])
logger = logging.getLogger(__name__)

@app.get("/health/live")
async def health_live():
    """Liveness probe confirming the process is running without checking dependencies."""
    return {"status": "live"}

@app.get("/health/ready")
async def health_ready():
    """Readiness probe checking Redis and MinIO connectivity (no Postgres access)."""
    redis = await get_redis_client()
    try:
        await redis.ping()
        await asyncio.wait_for(asyncio.to_thread(storage.client.list_buckets), timeout=18)
    except Exception as exc:
        logger.warning("Driver Gateway dependency check failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Driver Gateway dependencies are unavailable.") from exc
    return {"status": "ready", "redis": "ready", "object_storage": "ready"}
