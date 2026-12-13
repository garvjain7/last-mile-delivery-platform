"""Authentication guard for the unified driver session."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from jose import JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db_models.models import User
from services.core_api.app.admin.security import _origin_matches
from services.core_api.app.config import config
from services.core_api.app.auth.security import decode_access_token
from services.core_api.app.database.connection import get_db_session


async def require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin") or request.headers.get("referer", "")
    allowed = [config.public_base_url.rstrip("/")]
    if config.env == "test":
        allowed.append("http://testserver")
    if not origin or not any(_origin_matches(origin, base) for base in allowed if base):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Request origin is not allowed.")


async def require_driver(
    access_token: Optional[str] = Cookie(None),
    authorization: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db_session),
) -> User:
    token = authorization.removeprefix("Bearer ") if authorization and authorization.startswith("Bearer ") else access_token
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    try:
        claims = decode_access_token(token)
        user_id = uuid.UUID(claims.get("sub", ""))
    except (JWTError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session.") from exc
    user = await db.scalar(select(User).options(selectinload(User.roles), selectinload(User.driver_profile)).where(User.id == user_id))
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session.")
    if user.locked_until is not None and user.locked_until > datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session.")
    roles = {role.role.value for role in user.roles}
    if "driver" not in roles or user.driver_profile is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Driver access required.")
    return user
