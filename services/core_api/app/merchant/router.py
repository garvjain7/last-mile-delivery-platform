"""Merchant portal routes. Every resource is scoped to the authenticated merchant context."""

from __future__ import annotations

import base64
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db_models.models import (
    MerchantMember, Order, OrderStatus, User, UserRole, UserRole_, Warehouse, WarehouseStaff,
)
from services.core_api.app.admin.security import csrf_check
from services.core_api.app.database.connection import get_db_session
from services.core_api.app.merchant.company_service import update_company_contact
from services.core_api.app.merchant.deps import MerchantContext, require_merchant_member, require_owner
from services.core_api.app.merchant.notifications_service import (
    list_notifications, mark_notifications_read, unread_count,
)
from services.core_api.app.merchant.orders_service import build_label_rows, reject_order, send_order
from services.core_api.app.merchant.schemas import (
    BulkSendBody, CompanyContactPatch, LabelsBody, ReadNotificationsBody,
    RejectOrderBody, SendOrderBody, TeamMemberCreate, TeamMemberPatch,
)
from services.core_api.app.merchant.team_service import (
    add_team_member, change_team_role, deactivate_team_member, list_team, regenerate_setup_link,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/merchant", tags=["Merchant"], dependencies=[Depends(csrf_check)])
_STATUS_LABELS = {
    "placed": "New", "sent": "Sent to warehouse", "pending": "At warehouse", "assigned": "Assigned",
    "out_for_delivery": "Out for delivery", "delivered": "Delivered", "attempt_failed": "Attempt failed",
    "returned": "Returned", "cancelled": "Cancelled",
}


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "detail": message})


def _cursor(created_at: datetime, order_id: uuid.UUID) -> str:
    packed = json.dumps([created_at.isoformat(), str(order_id)], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(packed).decode().rstrip("=")


def _parse_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        packed = cursor + "=" * (-len(cursor) % 4)
        created_at, order_id = json.loads(base64.urlsafe_b64decode(packed.encode()))
        parsed = datetime.fromisoformat(created_at)
        if parsed.tzinfo is None:
            raise ValueError("cursor timestamp must include timezone")
        return parsed, uuid.UUID(order_id)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise _error(422, "INVALID_CURSOR", "Invalid cursor.") from exc


def _order_item(order: Order, warehouse=None) -> dict:
    return {
        "id": str(order.id), "tracking_token": order.tracking_token, "status": order.status.value,
        "created_at": order.created_at, "recipient": {"name": order.recipient_name, "phone": order.recipient_phone},
        "delivery_address": order.delivery_address,
        "parcel": {"weight_kg": float(order.weight_kg), "volume_m3": float(order.volume_m3)},
        "warehouse": ({"id": str(warehouse.id), "code": warehouse.code, "name": warehouse.name,
                       "address": warehouse.address} if warehouse else None),
    }


async def _actor_types(db: AsyncSession, ctx: MerchantContext, order: Order) -> dict[uuid.UUID, str]:
    actor_ids = {event.actor_user_id for event in order.events if event.actor_user_id}
    if not actor_ids:
        return {}
    types = {actor_id: "system" for actor_id in actor_ids}
    merchant_ids = (await db.scalars(select(MerchantMember.user_id).where(
        MerchantMember.merchant_id == ctx.merchant.id, MerchantMember.user_id.in_(actor_ids)))).all()
    for actor_id in merchant_ids:
        types[actor_id] = "merchant"
    warehouse_ids = (await db.scalars(select(WarehouseStaff.user_id).where(
        WarehouseStaff.user_id.in_(actor_ids), WarehouseStaff.warehouse_id == order.warehouse_id
    ))).all() if order.warehouse_id else []
    for actor_id in warehouse_ids:
        types[actor_id] = "warehouse"
    customer_ids = (await db.scalars(select(UserRole_.user_id).where(
        UserRole_.user_id.in_(actor_ids), UserRole_.role == UserRole.customer))).all()
    for actor_id in customer_ids:
        types[actor_id] = "customer"
    return types


def _order_detail(order: Order, warehouse, actors: dict[uuid.UUID, str]) -> dict:
    payload = _order_item(order, warehouse)
    payload.update({
        "merchant_order_ref": order.merchant_order_ref,
        "delivery_window": {"earliest": order.window_earliest, "latest": order.window_latest},
        "timeline": [{
            "status": event.to_status.value, "at": event.occurred_at,
            "actor_type": actors.get(event.actor_user_id, "system"),
            **({"reason_code": event.reason_code.value} if event.reason_code else {}),
            **({"note": event.note} if event.note and actors.get(event.actor_user_id) == "merchant" else {}),
        } for event in sorted(order.events, key=lambda row: (row.occurred_at, row.id))],
    })
    return payload


def _utc_filter(value: datetime | None, name: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise _error(422, "INVALID_TIMESTAMP", f"{name} must include a timezone.")
    return value.astimezone(timezone.utc)


@router.get("/me")
async def merchant_me(ctx: MerchantContext = Depends(require_merchant_member)):
    return {"user": {"id": str(ctx.user.id), "email": str(ctx.user.email) if ctx.user.email else None,
                      "phone": ctx.user.phone, "full_name": ctx.user.full_name},
            "merchant": {"id": str(ctx.merchant.id), "name": ctx.merchant.name},
            "member_role": ctx.member_role}


@router.get("/company")
async def get_company(ctx: MerchantContext = Depends(require_merchant_member)):
    return {"id": str(ctx.merchant.id), "name": ctx.merchant.name,
            "contact": {"email": str(ctx.merchant.contact_email) if ctx.merchant.contact_email else None,
                        "phone": ctx.merchant.contact_phone}, "is_active": ctx.merchant.is_active}


@router.patch("/company")
async def patch_company(body: CompanyContactPatch, ctx: MerchantContext = Depends(require_owner),
                        db: AsyncSession = Depends(get_db_session)):
    return await update_company_contact(db, ctx, body)


@router.get("/dashboard")
async def merchant_dashboard(ctx: MerchantContext = Depends(require_merchant_member),
                             db: AsyncSession = Depends(get_db_session)):
    grouped = await db.execute(select(Order.status, func.count()).where(
        Order.merchant_id == ctx.merchant.id).group_by(Order.status))
    counts = {status.value: count for status, count in grouped}
    action_orders = (await db.scalars(select(Order).where(
        Order.merchant_id == ctx.merchant.id, Order.status == OrderStatus.placed
    ).order_by(Order.created_at, Order.id).limit(10))).all()
    in_delivery = sum(counts.get(value, 0) for value in ("pending", "assigned", "out_for_delivery"))
    exceptions = sum(counts.get(value, 0) for value in ("attempt_failed", "returned"))
    return {"counts": {"placed": counts.get("placed", 0), "sent": counts.get("sent", 0),
                        "in_delivery": in_delivery, "delivered": counts.get("delivered", 0),
                        "exceptions": exceptions, "cancelled": counts.get("cancelled", 0)},
            "needs_action": [_order_item(order) for order in action_orders],
            "unread_notifications": await unread_count(db, ctx)}


@router.get("/orders")
async def merchant_orders(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    q: str = Query(default="", max_length=120), from_: Optional[datetime] = Query(default=None, alias="from"),
    to: Optional[datetime] = None, limit: int = Query(default=25, ge=1, le=100), cursor: Optional[str] = None,
    ctx: MerchantContext = Depends(require_merchant_member), db: AsyncSession = Depends(get_db_session),
):
    conditions = [Order.merchant_id == ctx.merchant.id]
    if status_filter and status_filter not in {"all"}:
        names = [part.strip() for part in status_filter.split(",") if part.strip()]
        try:
            statuses = [OrderStatus(name) for name in names]
        except ValueError as exc:
            raise _error(422, "INVALID_STATUS", "One or more order statuses are invalid.") from exc
        conditions.append(Order.status.in_(statuses))
    start, end = _utc_filter(from_, "from"), _utc_filter(to, "to")
    if start:
        conditions.append(Order.created_at >= start)
    if end:
        conditions.append(Order.created_at <= end)
    if q.strip():
        query = q.strip()
        if len(query) == 10 and query.isascii() and query.isalpha():
            conditions.append(or_(Order.tracking_token == query.upper(),
                                  Order.recipient_name.ilike(query.replace("%", "\\%").replace("_", "\\_") + "%", escape="\\")))
        else:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(Order.recipient_name.ilike(escaped + "%", escape="\\"))
    if cursor:
        created_at, order_id = _parse_cursor(cursor)
        conditions.append(or_(Order.created_at < created_at,
                              (Order.created_at == created_at) & (Order.id < order_id)))
    result = await db.execute(select(Order, Warehouse).outerjoin(Warehouse, Warehouse.id == Order.warehouse_id)
        .where(*conditions).order_by(Order.created_at.desc(), Order.id.desc()).limit(limit + 1))
    rows = result.all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [_order_item(order, warehouse) for order, warehouse in rows],
            "next_cursor": _cursor(rows[-1][0].created_at, rows[-1][0].id) if has_more and rows else None}


@router.get("/orders/{order_id}")
async def merchant_order_detail(order_id: uuid.UUID, ctx: MerchantContext = Depends(require_merchant_member),
                                db: AsyncSession = Depends(get_db_session)):
    order = await db.scalar(select(Order).options(selectinload(Order.events), selectinload(Order.warehouse)).where(
        Order.id == order_id, Order.merchant_id == ctx.merchant.id))
    if order is None:
        raise _error(404, "ORDER_NOT_FOUND", "Order not found.")
    return _order_detail(order, order.warehouse, await _actor_types(db, ctx, order))


@router.post("/orders/{order_id}/send")
async def merchant_send_order(order_id: uuid.UUID, body: SendOrderBody,
                              ctx: MerchantContext = Depends(require_merchant_member),
                              db: AsyncSession = Depends(get_db_session)):
    order, warehouse = await send_order(db, ctx, order_id, parcel_confirmed=body.parcel_confirmed,
                                        parcel=body.parcel, internal_ref=body.internal_ref)
    return _order_item(order, warehouse)


@router.post("/orders/{order_id}/reject")
async def merchant_reject_order(order_id: uuid.UUID, body: RejectOrderBody,
                                ctx: MerchantContext = Depends(require_merchant_member),
                                db: AsyncSession = Depends(get_db_session)):
    order = await reject_order(db, ctx, order_id, body.reason_code, body.note)
    warehouse = await db.get(Warehouse, order.warehouse_id) if order.warehouse_id else None
    return _order_item(order, warehouse)


@router.post("/orders/bulk-send")
async def bulk_send_orders(body: BulkSendBody, ctx: MerchantContext = Depends(require_merchant_member),
                           db: AsyncSession = Depends(get_db_session)):
    if not body.parcel_confirmed:
        raise _error(422, "PARCEL_NOT_CONFIRMED", "Confirm the parcel measurements before bulk handoff.")
    results = []
    for order_id in dict.fromkeys(body.order_ids):
        try:
            order, _warehouse = await send_order(db, ctx, order_id, parcel_confirmed=True, parcel=None, internal_ref=None)
            results.append({"order_id": str(order_id), "ok": True, "status": order.status.value})
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            results.append({"order_id": str(order_id), "ok": False, "error_code": detail.get("code", "ERROR")})
    return {"results": results}


@router.post("/orders/labels")
async def merchant_labels(body: LabelsBody, ctx: MerchantContext = Depends(require_merchant_member),
                          db: AsyncSession = Depends(get_db_session)):
    labels, skipped = await build_label_rows(db, ctx, body.order_ids)
    return {"labels": labels, "skipped": skipped}


@router.get("/notifications")
async def get_notifications(unread_only: bool = False, limit: int = Query(default=25, ge=1, le=100),
                            cursor: Optional[str] = None, ctx: MerchantContext = Depends(require_merchant_member),
                            db: AsyncSession = Depends(get_db_session)):
    return await list_notifications(db, ctx, unread_only=unread_only, limit=limit, cursor=cursor)


@router.get("/notifications/unread-count")
async def get_unread_count(ctx: MerchantContext = Depends(require_merchant_member),
                           db: AsyncSession = Depends(get_db_session)):
    return {"count": await unread_count(db, ctx)}


@router.post("/notifications/read")
async def read_notifications(body: ReadNotificationsBody, ctx: MerchantContext = Depends(require_merchant_member),
                             db: AsyncSession = Depends(get_db_session)):
    return {"updated": await mark_notifications_read(db, ctx, ids=body.ids, all_rows=body.all)}


@router.get("/team")
async def merchant_team(ctx: MerchantContext = Depends(require_merchant_member), db: AsyncSession = Depends(get_db_session)):
    return await list_team(db, ctx)


@router.post("/team", status_code=201)
async def merchant_add_team_member(body: TeamMemberCreate, ctx: MerchantContext = Depends(require_owner),
                                   db: AsyncSession = Depends(get_db_session)):
    return await add_team_member(db, ctx, body, body.full_name)


@router.patch("/team/{user_id}")
async def merchant_change_member_role(user_id: uuid.UUID, body: TeamMemberPatch,
                                      ctx: MerchantContext = Depends(require_owner), db: AsyncSession = Depends(get_db_session)):
    return await change_team_role(db, ctx, user_id, body.member_role)


@router.delete("/team/{user_id}", status_code=204)
async def merchant_deactivate_member(user_id: uuid.UUID, ctx: MerchantContext = Depends(require_owner),
                                     db: AsyncSession = Depends(get_db_session)):
    await deactivate_team_member(db, ctx, user_id)
    return Response(status_code=204)


@router.post("/team/{user_id}/setup-link")
async def merchant_regenerate_setup_link(user_id: uuid.UUID, ctx: MerchantContext = Depends(require_owner),
                                         db: AsyncSession = Depends(get_db_session)):
    return {"setup_link": await regenerate_setup_link(db, ctx, user_id)}
