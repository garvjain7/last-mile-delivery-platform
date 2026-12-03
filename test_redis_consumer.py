
import asyncio
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.core.config import settings


async def main():
    stream = "routing_test_stream"
    group = "routing_test_group"
    consumer = "routing_test_worker"

    client = Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
    )

    try:
        # Create the group; start at the latest existing message
        try:
            await client.xgroup_create(
                stream,
                group,
                id="$",
                mkstream=True,
            )
            print("Consumer group created")
        except ResponseError as exc:
            if "BUSYGROUP" in str(exc):
                print("Consumer group already exists")
            else:
                raise

        # Publish a fresh message for this test
        message_id = await client.xadd(
            stream,
            {
                "event_type": "consumer_test",
                "message": "Test consumer processing",
            },
        )
        print("Published:", message_id)

        # Read new messages as a consumer-group member
        result = await client.xreadgroup(
            group,
            consumer,
            {stream: ">"},
            count=1,
            block=2000,
        )

        if not result:
            print("No new message received")
            return

        for stream_name, messages in result:
            for msg_id, fields in messages:
                print("Received:", msg_id, fields)

                # Acknowledge only after successful processing
                await client.xack(stream_name, group, msg_id)
                print("Acknowledged:", msg_id)

        pending = await client.xpending(stream, group)
        print("Pending message count:", pending["pending"])

    except Exception as exc:
        print("Consumer test failed:", type(exc).__name__, str(exc))
    finally:
        await client.aclose()


asyncio.run(main())
