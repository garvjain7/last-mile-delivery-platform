
import asyncio
import socket
from urllib.parse import urlparse

from app.core.config import settings
from redis.asyncio import Redis


async def main():
    url = urlparse(settings.REDIS_URL)
    host = url.hostname
    port = url.port or 6379

    print("Protocol:", url.scheme)
    print("Host present:", bool(host))
    print("Port:", port)

    if url.scheme != "rediss" or not host:
        print("Check REDIS_URL format in .env")
        return

    try:
        addresses = socket.getaddrinfo(host, port)
        print("DNS resolution: OK")

        with socket.create_connection((host, port), timeout=5):
            print("TCP connection: OK")

    except Exception as exc:
        print("Network test failed:", type(exc).__name__)
        return

    client = Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )

    try:
        print("Redis PING:", await client.ping())
    except Exception as exc:
        print("Redis test failed:", type(exc).__name__)
    finally:
        await client.aclose()


asyncio.run(main())
