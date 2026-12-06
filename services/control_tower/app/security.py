"""Stateless access-token and Origin checks for Control Tower endpoints."""

from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, WebSocket
from jose import JWTError, jwt

from services.control_tower.app.config import config


@dataclass(frozen=True)
class Identity:
    user_id: str
    roles: frozenset[str]
    expires_at: int


def _identity_from_token(token: str | None) -> Identity | None:
    if not token:
        return None
    try:
        claims: dict[str, Any] = jwt.decode(
            token, config.jwt_secret_key, algorithms=[config.jwt_algorithm]
        )
        user_id = claims.get("sub")
        roles = claims.get("roles")
        expires_at = claims.get("exp")
        if not isinstance(user_id, str) or not user_id or not isinstance(roles, list) or not isinstance(expires_at, int):
            return None
        return Identity(user_id, frozenset(role for role in roles if isinstance(role, str)), expires_at)
    except (JWTError, TypeError, ValueError):
        return None


def verify_origin(origin: str | None) -> bool:
    return bool(origin and origin.rstrip("/") in config.allowed_origins)


def require_http_identity(request: Request, allowed_roles: set[str]) -> Identity:
    if not verify_origin(request.headers.get("origin")):
        raise HTTPException(status_code=403, detail="Untrusted Origin.")
    identity = _identity_from_token(request.cookies.get("access_token"))
    if identity is None:
        raise HTTPException(status_code=401, detail="Valid access token required.")
    if not identity.roles.intersection(allowed_roles):
        raise HTTPException(status_code=403, detail="Role is not allowed for this operation.")
    return identity


def websocket_identity(websocket: WebSocket, allowed_roles: set[str]) -> Identity | None:
    if not verify_origin(websocket.headers.get("origin")):
        return None
    identity = _identity_from_token(websocket.cookies.get("access_token"))
    if identity is None or not identity.roles.intersection(allowed_roles):
        return None
    return identity
