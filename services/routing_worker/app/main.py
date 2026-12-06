# ISOLATED COMPUTE ENGINE — No HTTP endpoints, pure consumer loop
# Main entrypoint launching Routing Worker persistent consumer loops.

import asyncio
import logging

from services.routing_worker.app.consumers.orders_consumer import run_orders_consumer
from services.routing_worker.app.consumers.rescue_consumer import run_rescue_consumer
from services.routing_worker.app.database.connection import engine
from streaming.client import close_redis_client

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("routing-worker")

async def main():
    """
    Launch route optimization. Terminal delivery persistence stays disabled until
    the authoritative schema defines its idempotency and attempt tables.
    """
    logger.info("Starting Routing Worker persistent consumer loops...")
    try:
        logger.warning(
            "Terminal delivery consumer is not started: schema.sql does not define "
            "processed_event or delivery_attempt tables."
        )
        await asyncio.gather(run_orders_consumer(), run_rescue_consumer())
    finally:
        await close_redis_client()
        await engine.dispose()

if __name__ == "__main__":
    asyncio.run(main())
