"""Idempotent Redis hot-state operations owned by Control Tower."""

import json
from datetime import datetime, timezone
from typing import Any

from redis.asyncio import Redis

DRIVER_KEY = "fleet:driver:active:{driver_id}"
ROUTE_KEY = "fleet:route:{route_id}"
DRIVER_HASH_TTL_SECONDS = 12 * 60 * 60

_APPLY_LOCATION = """
local old_score = tonumber(redis.call('HGET', KEYS[1], 'last_ping_score') or '-1')
local new_score = tonumber(ARGV[1])
if old_score >= new_score then return 0 end
redis.call('HSET', KEYS[1],
  'lat', ARGV[2], 'lng', ARGV[3], 'last_ping', ARGV[4],
  'last_ping_score', ARGV[1], 'current_route_id', ARGV[5], 'status', ARGV[6])
redis.call('EXPIRE', KEYS[1], ARGV[7])
redis.call('SADD', KEYS[2], ARGV[8])
redis.call('ZADD', KEYS[3], new_score, ARGV[8])
return 1
"""

_UPSERT_ROUTE = """
local old_version = tonumber(redis.call('HGET', KEYS[1], 'version') or '0')
local version = tonumber(ARGV[1])
if version <= old_version then return 0 end
redis.call('HSET', KEYS[1], 'version', ARGV[1], 'driver_id', ARGV[2],
  'vehicle_id', ARGV[3], 'stops', ARGV[4], 'total', ARGV[5], 'status', ARGV[7])
redis.call('SADD', KEYS[2], ARGV[6])
local lock = redis.call('GET', KEYS[3])
local base_version = tonumber(redis.call('HGET', KEYS[1], 'rescue_base_version') or '0')
if lock and version > base_version then
  redis.call('DEL', KEYS[3])
  redis.call('HDEL', KEYS[1], 'rescue_base_version')
end
return 1
"""

_START_RESCUE = """
if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 0 then return -1 end
local version = redis.call('HGET', KEYS[2], 'version') or '0'
if redis.call('SET', KEYS[3], ARGV[2], 'NX', 'EX', ARGV[3]) == false then return 0 end
redis.call('HSET', KEYS[2], 'rescue_base_version', version)
return 1
"""

_RELEASE_RESCUE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('DEL', KEYS[1])
  redis.call('HDEL', KEYS[2], 'rescue_base_version')
  return 1
end
return 0
"""


def _timestamp(value: str) -> tuple[str, float]:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    return parsed.isoformat(), parsed.timestamp()


class FleetStateManager:
    """Store only current driver and active-route state in the shared Redis pool."""

    def __init__(self, redis_client: Redis):
        self.redis = redis_client

    async def apply_location(self, event: dict[str, Any]) -> bool:
        last_ping, score = _timestamp(str(event["timestamp"]))
        driver_id = str(event["driver_id"])
        route_id = str(event.get("current_route_id") or "")
        route_status = await self.redis.hget(ROUTE_KEY.format(route_id=route_id), "status") if route_id else None
        status = ("on_route" if route_status == "in_progress" else "assigned") if route_id else "idle"
        changed = await self.redis.eval(
            _APPLY_LOCATION, 3,
            DRIVER_KEY.format(driver_id=driver_id), "fleet:drivers", "fleet:last_ping",
            str(score), str(event["latitude"]), str(event["longitude"]), last_ping,
            route_id, status, str(DRIVER_HASH_TTL_SECONDS), driver_id,
        )
        return bool(changed)

    async def apply_arrival(self, driver_id: str, order_id: str) -> dict[str, Any]:
        key = DRIVER_KEY.format(driver_id=driver_id)
        await self.redis.hset(key, mapping={"at_order_id": order_id})
        await self.redis.expire(key, DRIVER_HASH_TTL_SECONDS)
        await self.redis.sadd("fleet:drivers", driver_id)
        return {"type": "driver.updated", "driver_id": driver_id, "at_order_id": order_id}

    async def apply_route_started(self, driver_id: str, route_id: str) -> dict[str, Any]:
        key = DRIVER_KEY.format(driver_id=driver_id)
        await self.redis.hset(key, mapping={"current_route_id": route_id, "status": "on_route"})
        await self.redis.hset(ROUTE_KEY.format(route_id=route_id), mapping={"status": "in_progress"})
        await self.redis.expire(key, DRIVER_HASH_TTL_SECONDS)
        await self.redis.sadd("fleet:drivers", driver_id)
        return {"type": "driver.updated", "driver_id": driver_id,
                "current_route_id": route_id, "status": "on_route",
                "route_status": "in_progress", "stale": False}

    async def apply_driver_checkpoint(self, event: dict[str, Any]) -> dict[str, Any]:
        """Store pickup and proof checkpoints and return a live dashboard delta."""
        event_type = str(event["event_type"])
        route_id = str(event["route_id"])
        order_id = str(event["order_id"])
        if event_type == "pickup.confirmed":
            await self.redis.hset(ROUTE_KEY.format(route_id=route_id), mapping={"pickup_confirmed": "true"})
        elif event_type == "pod.captured":
            proof_key = f"fleet:route:{route_id}:proof:{order_id}"
            await self.redis.sadd(proof_key, str(event["event_id"]))
            await self.redis.expire(proof_key, DRIVER_HASH_TTL_SECONDS)
        return {
            "type": event_type, "route_id": route_id, "order_id": order_id,
            "driver_id": str(event["driver_id"]), "event_id": str(event["event_id"]),
        }

    async def apply_terminal(self, event: dict[str, Any], outcome: str) -> dict[str, Any] | None:
        route_id = str(event.get("current_route_id") or "")
        driver_id = str(event.get("driver_id") or "")
        order_id = str(event.get("order_id") or "")
        if not route_id and driver_id:
            route_id = await self.redis.hget(DRIVER_KEY.format(driver_id=driver_id), "current_route_id") or ""
        if not route_id or not order_id:
            return None
        done_key = f"fleet:route:{route_id}:done"
        failed_key = f"fleet:route:{route_id}:failed"
        failure_key = f"fleet:route:{route_id}:failures"
        if outcome == "delivery.completed":
            await self.redis.sadd(done_key, order_id)
            await self.redis.srem(failed_key, order_id)
            await self.redis.hdel(failure_key, order_id)
        else:
            await self.redis.sadd(failed_key, order_id)
            await self.redis.srem(done_key, order_id)
            await self.redis.hset(failure_key, order_id, str(event.get("failure_reason") or "other"))
        await self.redis.hdel(DRIVER_KEY.format(driver_id=driver_id), "at_order_id")
        await self.redis.sadd("fleet:drivers", driver_id)
        await self.redis.expire(done_key, DRIVER_HASH_TTL_SECONDS)
        await self.redis.expire(failed_key, DRIVER_HASH_TTL_SECONDS)
        await self.redis.expire(failure_key, DRIVER_HASH_TTL_SECONDS)
        progress = await self.route_progress(route_id)
        if progress is None:
            return {"type": "route.progress", "route_id": route_id, "total": 0, "done": 0, "failed": 0}
        if progress["done"] + progress["failed"] >= progress["total"]:
            await self.redis.srem("fleet:routes:active", route_id)
            await self.redis.hset(ROUTE_KEY.format(route_id=route_id), "status", "completed")
            driver_key = DRIVER_KEY.format(driver_id=driver_id)
            current_route_id = await self.redis.hget(driver_key, "current_route_id")
            if current_route_id == route_id:
                await self.redis.hset(driver_key, mapping={"current_route_id": "", "status": "idle"})
            await self.redis.expire(ROUTE_KEY.format(route_id=route_id), DRIVER_HASH_TTL_SECONDS)
            return {"type": "route.completed", **progress}
        return {"type": "route.progress", **progress}

    async def apply_route(self, event: dict[str, Any]) -> bool:
        route_id = str(event["route_id"])
        stops = event["stops"]
        if isinstance(stops, str):
            stops = json.loads(stops)
        done_count = await self.redis.scard(f"fleet:route:{route_id}:done")
        failed_count = await self.redis.scard(f"fleet:route:{route_id}:failed")
        total = len(stops) + done_count + failed_count
        updated = await self.redis.eval(
            _UPSERT_ROUTE, 3,
            ROUTE_KEY.format(route_id=route_id), "fleet:routes:active", f"fleet:rescue:{route_id}",
            str(int(event["version"])), str(event["driver_id"]), str(event["vehicle_id"]),
            json.dumps(stops, separators=(",", ":")), str(total), route_id,
            str(event.get("status") or "planned"),
        )
        if updated:
            await self.redis.hset(
                ROUTE_KEY.format(route_id=route_id),
                mapping={
                    "driver_name": str(event["driver_name"]),
                    "vehicle_registration": str(event["vehicle_registration"]),
                },
            )
            await self.redis.hset(
                DRIVER_KEY.format(driver_id=str(event["driver_id"])),
                mapping={
                    "current_route_id": route_id,
                    "status": "on_route" if event.get("status") == "in_progress" else "assigned",
                },
            )
            await self.redis.expire(DRIVER_KEY.format(driver_id=str(event["driver_id"])), DRIVER_HASH_TTL_SECONDS)
            await self.redis.sadd("fleet:drivers", str(event["driver_id"]))
        return bool(updated)

    async def route_progress(self, route_id: str) -> dict[str, Any] | None:
        route = await self.redis.hgetall(ROUTE_KEY.format(route_id=route_id))
        if not route:
            return None
        done = await self.redis.scard(f"fleet:route:{route_id}:done")
        failed = await self.redis.scard(f"fleet:route:{route_id}:failed")
        return {"route_id": route_id, "total": int(route.get("total", "0")), "done": done, "failed": failed}

    async def rescue_lock(self, route_id: str, event_id: str, ttl_seconds: int = 60) -> int:
        return int(await self.redis.eval(
            _START_RESCUE, 3, "fleet:routes:active", ROUTE_KEY.format(route_id=route_id),
            f"fleet:rescue:{route_id}", route_id, event_id, str(ttl_seconds),
        ))

    async def release_rescue_lock(self, route_id: str, event_id: str) -> None:
        await self.redis.eval(
            _RELEASE_RESCUE, 2, f"fleet:rescue:{route_id}", ROUTE_KEY.format(route_id=route_id), event_id,
        )

    async def remove_expired_driver(self, driver_id: str) -> None:
        if not await self.redis.exists(DRIVER_KEY.format(driver_id=driver_id)):
            await self.redis.srem("fleet:drivers", driver_id)
            await self.redis.zrem("fleet:last_ping", driver_id)

    async def snapshot(self, stale_after_seconds: int) -> dict[str, Any]:
        now = datetime.now(timezone.utc).timestamp()
        stale_before = now - stale_after_seconds
        driver_ids = sorted(await self.redis.smembers("fleet:drivers"))
        route_ids = sorted(await self.redis.smembers("fleet:routes:active"))
        pipe = self.redis.pipeline(transaction=False)
        for driver_id in driver_ids:
            pipe.hgetall(DRIVER_KEY.format(driver_id=driver_id))
            pipe.zscore("fleet:last_ping", driver_id)
        driver_results = await pipe.execute() if driver_ids else []
        drivers = []
        for index, driver_id in enumerate(driver_ids):
            data, score = driver_results[index * 2:index * 2 + 2]
            if not data:
                await self.remove_expired_driver(driver_id)
                continue
            route_id = data.get("current_route_id") or ""
            drivers.append({
                "driver_id": driver_id,
                "lat": _as_number(data.get("lat")),
                "lng": _as_number(data.get("lng")),
                "last_ping": data.get("last_ping"),
                "current_route_id": route_id or None,
                "status": data.get("status", "on_route" if route_id else "idle"),
                "stale": score is None or float(score) < stale_before,
                "at_order_id": data.get("at_order_id"),
            })
        route_pipe = self.redis.pipeline(transaction=False)
        for route_id in route_ids:
            route_pipe.hgetall(ROUTE_KEY.format(route_id=route_id))
            route_pipe.scard(f"fleet:route:{route_id}:done")
            route_pipe.scard(f"fleet:route:{route_id}:failed")
        route_results = await route_pipe.execute() if route_ids else []
        routes = []
        for index, route_id in enumerate(route_ids):
            row, done, failed = route_results[index * 3:index * 3 + 3]
            if not row:
                await self.redis.srem("fleet:routes:active", route_id)
                continue
            try:
                stops = json.loads(row.get("stops", "[]"))
            except json.JSONDecodeError:
                stops = []
            routes.append({
                "route_id": route_id,
                "version": int(row.get("version", "1")),
                "driver_id": row.get("driver_id"),
                "driver_name": row.get("driver_name"),
                "vehicle_id": row.get("vehicle_id"),
                "vehicle_registration": row.get("vehicle_registration"),
                "status": row.get("status", "in_progress"),
                "total": int(row.get("total", "0")),
                "done": int(done),
                "failed": int(failed),
                "stops": stops,
                "failures": await self.redis.hgetall(f"fleet:route:{route_id}:failures"),
                "rescue_pending": bool(await self.redis.exists(f"fleet:rescue:{route_id}")),
            })
        return {"type": "snapshot", "server_time": datetime.now(timezone.utc).isoformat(), "drivers": drivers, "routes": routes}


def _as_number(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
