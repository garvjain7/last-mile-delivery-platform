"""Broadcast only stale-state transitions and clean expired driver keys."""

import asyncio
import logging
import time
from collections.abc import Callable

from services.control_tower.app.config import config
from services.control_tower.app.fleet_state.manager import FleetStateManager
from services.control_tower.app.websockets.manager import manager as websocket_manager
from streaming.client import get_redis_client

logger = logging.getLogger(__name__)


async def run_stale_monitor(on_ready: Callable[[], None]) -> None:
    redis_client = await get_redis_client()
    state = FleetStateManager(redis_client)

    async def stale_ids() -> set[str]:
        now = time.time()
        active_ids = await redis_client.smembers("fleet:drivers")
        for driver_id in active_ids:
            await state.remove_expired_driver(driver_id)
        result = await redis_client.zrangebyscore("fleet:last_ping", "-inf", now - config.stale_after_seconds)
        current = set(result)
        for driver_id in tuple(current):
            if not await redis_client.exists(f"fleet:driver:active:{driver_id}"):
                await state.remove_expired_driver(driver_id)
                current.discard(driver_id)
        return current

    reported_stale = await stale_ids()
    on_ready()
    while True:
        await asyncio.sleep(config.stale_poll_seconds)
        current_stale = await stale_ids()
        for driver_id in sorted(current_stale - reported_stale):
            await websocket_manager.broadcast({"type": "driver.stale", "driver_id": driver_id})
        for driver_id in sorted(reported_stale - current_stale):
            await websocket_manager.broadcast({"type": "driver.recovered", "driver_id": driver_id})
        reported_stale = current_stale
