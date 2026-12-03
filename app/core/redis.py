
import json

from redis.asyncio import Redis
from app.core.config import settings

redis_client = Redis.from_url(
    settings.REDIS_URL,
    decode_responses=True,
    socket_connect_timeout=5,
    socket_timeout=5,
)

CACHE_HITS_KEY = "routing:cache:hits"
CACHE_MISSES_KEY = "routing:cache:misses"


async def check_redis_connection() -> bool:
    return bool(await redis_client.ping())


async def get_cached_data(key: str):
    cached_data = await redis_client.get(key)

    if cached_data is None:
        await redis_client.incr(CACHE_MISSES_KEY)
        return None

    await redis_client.incr(CACHE_HITS_KEY)
    return json.loads(cached_data)


async def set_cached_data(key: str, data, ttl: int = 3600):
    await redis_client.set(
        key,
        json.dumps(data),
        ex=ttl,
    )


async def get_cache_statistics() -> dict:
    hits, misses = await redis_client.mget(
        CACHE_HITS_KEY,
        CACHE_MISSES_KEY,
    )

    hits = int(hits or 0)
    misses = int(misses or 0)
    total_requests = hits + misses

    hit_rate = (
        (hits / total_requests) * 100
        if total_requests > 0
        else 0
    )

    return {
        "cache_hits": hits,
        "cache_misses": misses,
        "total_requests": total_requests,
        "cache_hit_rate_percent": round(hit_rate, 2),
    }


async def reset_cache_statistics() -> dict:
    await redis_client.delete(
        CACHE_HITS_KEY,
        CACHE_MISSES_KEY,
    )

    return {"message": "Cache statistics reset successfully"}
