"""Owner-controlled merchant team lifecycle using shared account and reset-token tables."""

from __future__ import annotations

import asyncio
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from db_models.models import Merchant, MerchantMember, MerchantMemberRole, PasswordResetToken, RefreshToken, User, UserRole, UserRole_
from services.core_api.app.admin.common import RESET_TOKEN_TTL_HOURS, _issue_invite_token, _revoke_all_tokens
from services.core_api.app.auth.security import hash_password
from services.core_api.app.config import config
from services.core_api.app.merchant.deps import MerchantContext
from services.core_api.app.merchant.schemas import TeamMemberCreate


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "detail": message})


async def list_team(db: AsyncSession, ctx: MerchantContext) -> list[dict]:
    rows = (await db.execute(select(User, MerchantMember.member_role).join(
        MerchantMember, MerchantMember.user_id == User.id
    ).where(MerchantMember.merchant_id == ctx.merchant.id).order_by(User.created_at, User.id))).all()
    return [{"user_id": str(user.id), "email": str(user.email) if user.email else None,
             "phone": user.phone, "member_role": role.value, "is_active": user.is_active,
             "last_login_at": user.last_login_at} for user, role in rows]


async def _setup_link(db: AsyncSession, user: User) -> dict:
    raw = await _issue_invite_token(user, db)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=RESET_TOKEN_TTL_HOURS)
    return {"url": f"{config.public_base_url.rstrip('/')}/reset-password?token={raw}&invite=1",
            "expires_at": expires_at}


async def add_team_member(db: AsyncSession, ctx: MerchantContext, body: TeamMemberCreate, full_name: str) -> dict:
    merchant_id, actor_user_id = ctx.merchant.id, ctx.user.id
    identifier_condition = User.email == body.email if body.email else User.phone == body.phone
    existing = await db.scalar(select(User.id).where(identifier_condition))
    if existing is not None:
        raise _error(409, "IDENTIFIER_ALREADY_USED", "An account already uses this email or phone.")
    if db.in_transaction():
        await db.rollback()
    try:
        async with db.begin():
            random_password = secrets.token_urlsafe(36)
            password_hash = await asyncio.to_thread(hash_password, random_password)
            user = User(email=body.email, phone=body.phone, full_name=full_name.strip(), password_hash=password_hash)
            db.add(user)
            await db.flush()
            db.add(UserRole_(user_id=user.id, role=UserRole.merchant, granted_by=actor_user_id))
            db.add(MerchantMember(user_id=user.id, merchant_id=merchant_id, member_role=MerchantMemberRole.member))
            link = await _setup_link(db, user)
            response = {"user": {"id": str(user.id), "email": str(user.email) if user.email else None,
                                 "phone": user.phone, "full_name": user.full_name}, "setup_link": link}
    except IntegrityError as exc:
        await db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint in {"users_email_key", "users_phone_key"}:
            raise _error(409, "IDENTIFIER_ALREADY_USED", "An account already uses this email or phone.") from exc
        raise
    return response


async def _lock_merchant(db: AsyncSession, merchant_id: UUID) -> None:
    await db.scalar(select(Merchant.id).where(Merchant.id == merchant_id).with_for_update())


async def _active_owner_count(db: AsyncSession, merchant_id: UUID) -> int:
    return await db.scalar(select(func.count()).select_from(MerchantMember)
        .join(User, User.id == MerchantMember.user_id)
        .where(MerchantMember.merchant_id == merchant_id, MerchantMember.member_role == MerchantMemberRole.owner,
               User.is_active.is_(True))) or 0


async def change_team_role(db: AsyncSession, ctx: MerchantContext, user_id: UUID, member_role: str) -> dict:
    merchant_id = ctx.merchant.id
    if db.in_transaction():
        await db.rollback()
    async with db.begin():
        await _lock_merchant(db, merchant_id)
        member = await db.scalar(select(MerchantMember).where(
            MerchantMember.user_id == user_id, MerchantMember.merchant_id == merchant_id).with_for_update())
        if member is None:
            raise _error(404, "TEAM_MEMBER_NOT_FOUND", "Team member not found.")
        target_role = MerchantMemberRole(member_role)
        if member.member_role == MerchantMemberRole.owner and target_role == MerchantMemberRole.member:
            if await _active_owner_count(db, merchant_id) <= 1:
                raise _error(409, "LAST_OWNER", "A merchant must have at least one active owner.")
        member.member_role = target_role
        await db.flush()
    return {"user_id": str(user_id), "member_role": target_role.value}


async def deactivate_team_member(db: AsyncSession, ctx: MerchantContext, user_id: UUID) -> None:
    if user_id == ctx.user.id:
        raise _error(409, "CANNOT_REMOVE_SELF", "You cannot deactivate your own account.")
    merchant_id = ctx.merchant.id
    if db.in_transaction():
        await db.rollback()
    async with db.begin():
        await _lock_merchant(db, merchant_id)
        member = await db.scalar(select(MerchantMember).where(
            MerchantMember.user_id == user_id, MerchantMember.merchant_id == merchant_id).with_for_update())
        if member is None:
            raise _error(404, "TEAM_MEMBER_NOT_FOUND", "Team member not found.")
        user = await db.scalar(select(User).where(User.id == user_id).with_for_update())
        if member.member_role == MerchantMemberRole.owner and user.is_active and await _active_owner_count(db, merchant_id) <= 1:
            raise _error(409, "LAST_OWNER", "A merchant must have at least one active owner.")
        user.is_active = False
        await _revoke_all_tokens(user, db)


async def regenerate_setup_link(db: AsyncSession, ctx: MerchantContext, user_id: UUID) -> dict:
    merchant_id = ctx.merchant.id
    if db.in_transaction():
        await db.rollback()
    async with db.begin():
        user = await db.scalar(select(User).join(MerchantMember, MerchantMember.user_id == User.id)
            .where(User.id == user_id, MerchantMember.merchant_id == merchant_id).with_for_update())
        if user is None:
            raise _error(404, "TEAM_MEMBER_NOT_FOUND", "Team member not found.")
        if not user.is_active:
            raise _error(409, "ACCOUNT_INACTIVE", "An inactive account cannot receive a password setup link.")
        return await _setup_link(db, user)
