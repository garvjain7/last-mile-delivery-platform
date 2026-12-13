"""Short-lived delivery verification lifecycle stored only in Redis."""

from __future__ import annotations

import secrets
from datetime import timezone

from db_models.models import Order
from streaming.client import get_redis_client


def _key(order_id: str) -> str:
    return f"delivery:verification:{order_id}"


async def create_delivery_verification(order: Order) -> tuple[str, str]:
    """Create the fixed customer code and its active Redis order state."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    created_at = order.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    key = _key(str(order.id))
    state = {
        "order_id": str(order.id),
        "customer_id": str(order.customer_id) if order.customer_id else "",
        "merchant_id": str(order.merchant_id),
        "code": code,
        "status": "active",
        "created_at": created_at.isoformat(),
        "tracking_token": order.tracking_token,
        "recipient_name": order.recipient_name,
        "recipient_phone": order.recipient_phone,
        "delivery_address": order.delivery_address,
        "weight_kg": str(order.weight_kg),
        "volume_m3": str(order.volume_m3),
        "window_earliest": order.window_earliest.isoformat() if order.window_earliest else "",
        "window_latest": order.window_latest.isoformat() if order.window_latest else "",
    }
    redis = await get_redis_client()
    await redis.hset(key, mapping=state)
    return key, code


async def get_delivery_verification(order_id: str) -> dict[str, str]:
    redis = await get_redis_client()
    return await redis.hgetall(_key(order_id))


async def clear_delivery_verification(order_id: str) -> None:
    redis = await get_redis_client()
    await redis.delete(_key(order_id))
