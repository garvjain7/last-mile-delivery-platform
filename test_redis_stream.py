
import asyncio
from app.core.redis import redis_client


async def main():
    stream_name = "routing_test_stream"

    try:
        # Publish one test event to Redis Stream
        message_id = await redis_client.xadd(
            stream_name,
            {
                "event_type": "routing_test",
                "message": "Hello from the routing project",
            },
        )

        print("Published message ID:", message_id)

        # Read the newest message
        messages = await redis_client.xrevrange(
            stream_name,
            count=1,
        )

        print("Read messages:", messages)

    except Exception as exc:
        print("Redis Streams test failed:", type(exc).__name__)

    finally:
        await redis_client.aclose()


asyncio.run(main())
