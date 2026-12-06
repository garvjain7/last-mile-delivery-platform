"""Merchant notification reads with strict per-user and per-company scoping."""

from __future__ import annotations

import base64
import json
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db_models.models import Notification, Order
from services.core_api.app.merchant.deps import MerchantContext


def _encode_cursor(created_at: datetime, notification_id: UUID) -> str:
    payload = json.dumps([created_at.isoformat(), str(notification_id)], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = cursor + "=" * (-len(cursor) % 4)
        created_at, notification_id = json.loads(base64.urlsafe_b64decode(raw.encode()))
        return datetime.fromisoformat(created_at), UUID(notification_id)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid cursor") from exc


async def unread_count(db: AsyncSession, ctx: MerchantContext) -> int:
    count = await db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == ctx.user.id, Notification.merchant_id == ctx.merchant.id,
        Notification.read_at.is_(None)))
    return count or 0


async def list_notifications(db: AsyncSession, ctx: MerchantContext, *, unread_only: bool, limit: int, cursor: str | None) -> dict:
    conditions = [Notification.user_id == ctx.user.id, Notification.merchant_id == ctx.merchant.id]
    if unread_only:
        conditions.append(Notification.read_at.is_(None))
    if cursor:
        created_at, notification_id = _decode_cursor(cursor)
        conditions.append((Notification.created_at < created_at) |
                          ((Notification.created_at == created_at) & (Notification.id < notification_id)))
    result = await db.execute(select(Notification, Order.tracking_token)
        .join(Order, Order.id == Notification.order_id).where(*conditions)
        .order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit + 1))
    rows = result.all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [{"id": str(row[0].id), "type": row[0].type.value, "order_id": str(row[0].order_id),
                   "tracking_token": row[1], "created_at": row[0].created_at, "read_at": row[0].read_at}
                  for row in rows],
        "next_cursor": _encode_cursor(rows[-1][0].created_at, rows[-1][0].id) if has_more and rows else None,
        "unread_count": await unread_count(db, ctx),
    }


async def mark_notifications_read(db: AsyncSession, ctx: MerchantContext, *, ids: list[UUID] | None, all_rows: bool) -> int:
    conditions = [Notification.user_id == ctx.user.id, Notification.merchant_id == ctx.merchant.id,
                  Notification.read_at.is_(None)]
    if not all_rows:
        conditions.append(Notification.id.in_(ids or []))
    result = await db.execute(update(Notification).where(*conditions).values(read_at=func.now()))
    await db.commit()
    return result.rowcount or 0
