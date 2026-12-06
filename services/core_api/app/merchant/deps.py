"""Merchant authorization derived from the shared Core API session."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, status
from jose import JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db_models.models import Merchant, MerchantMember, User, UserRole, UserRole_
from services.core_api.app.auth.security import decode_access_token
from services.core_api.app.database.connection import get_db_session


@dataclass(frozen=True)
class MerchantContext:
    user: User
    merchant: Merchant
    member_role: str


async def require_merchant_member(
    access_token: Optional[str] = Cookie(None),
    authorization: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db_session),
) -> MerchantContext:
    token = authorization.removeprefix("Bearer ") if authorization and authorization.startswith("Bearer ") else access_token
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    try:
        user_id = uuid.UUID(decode_access_token(token).get("sub", ""))
    except (JWTError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session") from exc

    row = (await db.execute(
        select(User, Merchant, MerchantMember.member_role)
        .join(MerchantMember, MerchantMember.user_id == User.id)
        .join(Merchant, Merchant.id == MerchantMember.merchant_id)
        .join(UserRole_, (UserRole_.user_id == User.id) & (UserRole_.role == UserRole.merchant))
        .where(User.id == user_id)
    )).first()
    if row is None:
        raise HTTPException(status_code=403, detail={"code": "NOT_A_MERCHANT_USER", "detail": "Merchant access is required."})
    user, merchant, member_role = row
    now = datetime.now(timezone.utc)
    if not user.is_active or (user.locked_until is not None and user.locked_until > now):
        raise HTTPException(status_code=403, detail={"code": "NOT_A_MERCHANT_USER", "detail": "Merchant access is required."})
    if not merchant.is_active:
        raise HTTPException(status_code=403, detail={"code": "MERCHANT_INACTIVE", "detail": "This merchant account is inactive."})
    return MerchantContext(user=user, merchant=merchant, member_role=member_role.value)


async def require_owner(ctx: MerchantContext = Depends(require_merchant_member)) -> MerchantContext:
    if ctx.member_role != "owner":
        raise HTTPException(status_code=403, detail={"code": "OWNER_REQUIRED", "detail": "Merchant owner access is required."})
    return ctx

\n