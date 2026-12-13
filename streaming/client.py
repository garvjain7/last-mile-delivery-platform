# NATIVE REDIS STREAM STRUCTURE
# Unified async connection pool wrapper for redis.asyncio (supports Render Key-Value Valkey 8 & Redis 6/7)

import json
import os
from typing import Optional
import redis.asyncio as redis

# Global connection pool instance
_redis_client: Optional[redis.Redis] = None

async def get_redis_client() -> redis.Redis:
    """
    Get or initialize the shared async Redis client pool.
    Fully compatible with Render Key-Value (Valkey 8) and standard Redis.
    Connects via REDIS_URL environment variable (supports rediss:// or redis://).
    """
    global _redis_client
    if _redis_client is None:
        redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
        _redis_client = redis.from_url(
            redis_url,
            decode_responses=True,
            # Consumers use XREADGROUP with block=5000; the socket deadline
            # must exceed that intentional idle wait or an empty stream looks
            # like a Redis failure on every poll.
            socket_timeout=15.0,
            socket_connect_timeout=5.0
        )
    return _redis_client

async def close_redis_client() -> None:
    """Close the shared Redis client pool."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.close()
        _redis_client = None

async def add_to_stream(stream_name: str, fields: dict) -> str:
    """
    Publish an event to a Redis Stream, retaining approximately 50,000 entries.
    """
    client = await get_redis_client()
    encoded = {}
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, (dict, list, tuple)):
            encoded[key] = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
        elif isinstance(value, bool):
            encoded[key] = "true" if value else "false"
        else:
            encoded[key] = value
    return await client.xadd(stream_name, encoded, maxlen=50_000, approximate=True)
