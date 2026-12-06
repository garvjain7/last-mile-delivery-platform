"""Public merchant directory used by customer order creation."""

from __future__ import annotations

import hashlib
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from db_models.models import Merchant, MerchantMember, User, UserRole, UserRole_
from services.core_api.app.admin.security import get_client_ip
from services.core_api.app.database.connection import get_db_session
from streaming.client import get_redis_client

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/public", tags=["Public"])
_RATE_LIMIT_SCRIPT = "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],60); end; return n"


async def _rate_limit(request: Request) -> None:
    """Use Redis when available; keep public merchant search working through Redis outages."""
    ip = get_client_ip(request) or (request.client.host if request.client else "unknown")
    try:
        client = await get_redis_client()
        count = await client.eval(_RATE_LIMIT_SCRIPT, 1, f"rate:public:merchants:{ip}")
    except Exception:
        logger.exception("Public merchant directory rate limit unavailable; allowing request")
        return
    if count > 60:
        raise HTTPException(status_code=429, detail={"code": "RATE_LIMITED", "detail": "Too many requests."},
                            headers={"Retry-After": "60"})


@router.get("/merchants")
async def list_public_merchants(
    request: Request, response: Response,
    q: str = Query(default="", max_length=100), limit: int = Query(default=20, ge=1, le=50),
    db: AsyncSession = Depends(get_db_session),
):
    await _rate_limit(request)
    normalized = q.strip()
    cache_key = "public:merchants:" + hashlib.sha256(f"{normalized.casefold()}:{limit}".encode()).hexdigest()
    try:
        client = await get_redis_client()
        cached = await client.get(cache_key)
        if cached:
            response.headers["Cache-Control"] = "public, max-age=60"
            return json.loads(cached)
    except Exception:
        logger.exception("Public merchant directory cache unavailable; querying Postgres")

    eligible_member = exists(
        select(1).select_from(MerchantMember)
        .join(User, User.id == MerchantMember.user_id)
        .join(UserRole_, (UserRole_.user_id == User.id) & (UserRole_.role == UserRole.merchant))
        .where(MerchantMember.merchant_id == Merchant.id, User.is_active.is_(True))
    )
    statement = select(Merchant.id, Merchant.name).where(Merchant.is_active.is_(True), eligible_member)
    if normalized:
        escaped = normalized.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        statement = statement.where(Merchant.name.ilike(f"{escaped}%", escape="\\"))
    rows = (await db.execute(statement.order_by(Merchant.name, Merchant.id).limit(limit))).all()
    items = [{"id": str(row.id), "name": row.name} for row in rows]
    response.headers["Cache-Control"] = "public, max-age=60"
    try:
        client = await get_redis_client()
        await client.setex(cache_key, 60, json.dumps(items))
    except Exception:
        logger.exception("Public merchant directory cache write failed")
    return items
