
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.dashboard import router as dashboard_router
from app.api.health import router as health_router
from app.api.routing import router as routing_router
from fastapi import HTTPException
from redis.exceptions import RedisError

from app.core.redis import check_redis_connection

app = FastAPI(
    title="Last Mile Delivery Routing API",
    version="1.0.0",
    description="API for last-mile route optimization",
)


@app.get("/")
async def home():
    return {
        "message": "Last Mile Delivery Routing API",
        "status": "running",
    }


app.include_router(health_router)
app.include_router(routing_router)
app.include_router(dashboard_router)


@app.get("/health/redis")
async def redis_health():
    try:
        connected = await check_redis_connection()

        if connected:
            return {
                "service": "redis",
                "status": "connected",
            }

        raise HTTPException(
            status_code=503,
            detail="Redis is not responding",
        )

    except RedisError:
        raise HTTPException(
            status_code=503,
            detail="Redis connection failed. Check your configuration.",
        )


app.mount(
    "/dashboard",
    StaticFiles(
        directory=Path(__file__).resolve().parent.parent / "frontend",
        html=True,
    ),
    name="routing-dashboard",
)
