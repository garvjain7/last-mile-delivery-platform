"""Database-gated role panels served from the private frontend tree."""

from __future__ import annotations

import uuid
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Cookie, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from jose import JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db_models.models import User
from services.core_api.app.admin.security import ADMIN_SECURITY_HEADERS, fleet_manager_security_headers
from services.core_api.app.config import config
from services.core_api.app.auth.security import decode_access_token
from services.core_api.app.auth.dependencies import resolve_self_customer
from services.core_api.app.database.connection import get_db_session

router = APIRouter()
PANEL_ROOT = Path(__file__).resolve().parents[3] / "frontend" / "core-api"
_PANEL_SERVER_INSTANCE = uuid.uuid4().hex
_DEV_RELOAD_ROLES = {"admin", "merchant", "driver", "dispatcher", "fleet_manager"}
ADMIN_PAGE_FILES = {
    "overview": "index.html",
    "drivers": "drivers.html",
    "users": "users.html",
    "merchants": "merchants.html",
    "warehouses": "warehouses.html",
    "orders": "orders.html",
    "activity": "activity.html",
}


async def serve_panel(
    role: str,
    file: Path,
    request: Request,
    access_token: Optional[str],
    db: AsyncSession,
) -> Response:
    """Serve one role panel after resolving the active user and roles from Postgres."""
    if not access_token:
        return RedirectResponse(
            url=f"/login?next={quote(request.url.path, safe='/')}",
            status_code=302,
            headers=ADMIN_SECURITY_HEADERS,
        )

    try:
        payload = decode_access_token(access_token)
        user_id = uuid.UUID(payload.get("sub", ""))
    except (JWTError, ValueError, TypeError, AttributeError):
        return RedirectResponse(
            url=f"/login?next={quote(request.url.path, safe='/')}",
            status_code=302,
            headers=ADMIN_SECURITY_HEADERS,
        )

    user = await db.scalar(
        select(User)
        .options(selectinload(User.roles))
        .where(User.id == user_id)
    )
    if user is None or not user.is_active:
        return RedirectResponse(
            url=f"/login?next={quote(request.url.path, safe='/')}",
            status_code=302,
            headers=ADMIN_SECURITY_HEADERS,
        )

    now = datetime.now(timezone.utc)
    if user.locked_until is not None and user.locked_until > now:
        return RedirectResponse(
            url=f"/login?next={quote(request.url.path, safe='/')}",
            status_code=302,
            headers=ADMIN_SECURITY_HEADERS,
        )

    roles = {user_role.role.value for user_role in user.roles}
    # Merchant pages contain only the generic shell; /api/merchant/me is the
    # authoritative membership gate and renders the setup/inactive stub.
    allowed_roles = {role, "admin"} if role in {"fleet_manager", "dispatcher"} else {role}
    if not roles.intersection(allowed_roles) and role != "merchant":
        return PlainTextResponse("Access denied", status_code=403, headers=ADMIN_SECURITY_HEADERS)

    if not file.is_file():
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    headers = fleet_manager_security_headers() if role in {"fleet_manager", "dispatcher"} else ADMIN_SECURITY_HEADERS
    if role in _DEV_RELOAD_ROLES and file.suffix.lower() == ".html" and config.env.lower() != "production":
        html = file.read_text(encoding="utf-8")
        panel_path = role.replace("_", "-")
        html = html.replace(
            "</body>",
            f'<script src="/{panel_path}/assets/js/dev-reload.js" data-version-url="/dev/panel-version/{panel_path}" defer></script></body>',
        )
        return HTMLResponse(html, headers=headers)
    return FileResponse(file, headers=headers)


async def serve_panel_asset(
    role: str,
    asset_path: str,
) -> Response:
    """Serve role UI assets independently from database-backed page authorization."""
    asset_root = (PANEL_ROOT / role.replace("_", "-")).resolve()
    shared_admin_asset = None
    shared_dev_asset = None
    if role == "merchant" and asset_path in {"css/admin.css", "css/tokens.css"}:
        shared_admin_asset = (PANEL_ROOT / "admin" / asset_path).resolve()
    if asset_path == "js/dev-reload.js":
        shared_dev_asset = (PANEL_ROOT / "shared" / "js" / "panel-dev-reload.js").resolve()
    asset_file = shared_admin_asset or shared_dev_asset or (asset_root / asset_path).resolve()
    try:
        allowed_root = (
            (PANEL_ROOT / "admin").resolve() if shared_admin_asset
            else (PANEL_ROOT / "shared" / "js").resolve() if shared_dev_asset
            else asset_root
        )
        asset_file.relative_to(allowed_root)
    except ValueError:
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    if not asset_file.is_file():
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    headers = fleet_manager_security_headers() if role in {"fleet_manager", "dispatcher"} else ADMIN_SECURITY_HEADERS
    return FileResponse(asset_file, headers=headers)


async def serve_customer_panel(
    file: Path,
    request: Request,
    access_token: Optional[str],
    db: AsyncSession,
    user_id: Optional[str] = None,
) -> Response:
    """Serve a customer page or asset only to the matching active customer."""
    if not access_token:
        return RedirectResponse(
            url=f"/login?next={quote(request.url.path, safe='/')}",
            status_code=302,
            headers=ADMIN_SECURITY_HEADERS,
        )
    try:
        decode_access_token(access_token)
        path_user_id = uuid.UUID(user_id) if user_id is not None else None
    except (JWTError, ValueError, TypeError, AttributeError):
        return RedirectResponse(
            url=f"/login?next={quote(request.url.path, safe='/')}",
            status_code=302,
            headers=ADMIN_SECURITY_HEADERS,
        )
    customer = await resolve_self_customer(path_user_id, access_token, db)
    if customer is None:
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    if not file.is_file():
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    return FileResponse(file, headers=ADMIN_SECURITY_HEADERS)


@router.get("/users/assets/{asset_path:path}", include_in_schema=False)
async def customer_panel_asset(
    asset_path: str,
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    customer_root = (PANEL_ROOT / "customer").resolve()
    asset_file = (customer_root / asset_path).resolve()
    try:
        asset_file.relative_to(customer_root)
    except ValueError:
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    return await serve_customer_panel(asset_file, request, access_token, db)


@router.get("/users/{user_id}/orders/{order_id}", include_in_schema=False)
async def customer_order_page(
    user_id: str,
    order_id: str,
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    return await serve_customer_panel(PANEL_ROOT / "customer" / "order.html", request, access_token, db, user_id)


@router.get("/users/{user_id}/orders", include_in_schema=False)
async def customer_orders_page(
    user_id: str,
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    return await serve_customer_panel(PANEL_ROOT / "customer" / "orders.html", request, access_token, db, user_id)


@router.get("/users/{user_id}/request", include_in_schema=False)
async def customer_request_page(
    user_id: str,
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    return await serve_customer_panel(PANEL_ROOT / "customer" / "request.html", request, access_token, db, user_id)


@router.get("/users/{user_id}", include_in_schema=False)
async def customer_home_page(
    user_id: str,
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    return await serve_customer_panel(PANEL_ROOT / "customer" / "index.html", request, access_token, db, user_id)


@router.get("/admin/assets/{asset_path:path}", include_in_schema=False)
async def admin_panel_asset(
    asset_path: str,
) -> Response:
    return await serve_panel_asset("admin", asset_path)


@router.get("/admin", include_in_schema=False)
async def admin_panel(
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    return await serve_panel("admin", PANEL_ROOT / "admin" / ADMIN_PAGE_FILES["overview"], request, access_token, db)


@router.get("/admin/{page_name}", include_in_schema=False)
async def admin_subpage(
    page_name: str,
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    filename = ADMIN_PAGE_FILES.get(page_name)
    if filename is None or page_name == "overview":
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    return await serve_panel("admin", PANEL_ROOT / "admin" / filename, request, access_token, db)


@router.get("/dev/panel-version/{panel_role}", include_in_schema=False)
async def panel_dev_version(panel_role: str) -> Response:
    """Return a no-store fingerprint for local role-panel auto-reload."""
    if config.env.lower() == "production":
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    normalized_role = panel_role.replace("-", "_")
    if normalized_role not in _DEV_RELOAD_ROLES:
        return Response(status_code=404, headers=ADMIN_SECURITY_HEADERS)
    watched_roots = [PANEL_ROOT / panel_role, PANEL_ROOT / "shared"]
    if normalized_role == "merchant":
        watched_roots.extend((PANEL_ROOT / "admin" / "css", PANEL_ROOT / "shared" / "js" / "merchant"))
    fingerprint = hashlib.sha256(_PANEL_SERVER_INSTANCE.encode())
    for root in watched_roots:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            stat = path.stat()
            fingerprint.update(f"{path.relative_to(PANEL_ROOT)}:{stat.st_mtime_ns}:{stat.st_size}".encode())
    return JSONResponse({"version": fingerprint.hexdigest()}, headers=ADMIN_SECURITY_HEADERS)


@router.get("/merchant/assets/{asset_path:path}", include_in_schema=False)
async def merchant_panel_asset(asset_path: str) -> Response:
    return await serve_panel_asset("merchant", asset_path)


@router.get("/merchant", include_in_schema=False)
async def merchant_panel(
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    return await serve_panel("merchant", PANEL_ROOT / "merchant" / "index.html", request, access_token, db)


@router.get("/merchant/orders", include_in_schema=False)
async def merchant_orders_page(request: Request, access_token: Optional[str] = Cookie(None),
                               db: AsyncSession = Depends(get_db_session)) -> Response:
    return await serve_panel("merchant", PANEL_ROOT / "merchant" / "orders.html", request, access_token, db)


@router.get("/merchant/orders/{order_id}", include_in_schema=False)
async def merchant_order_page(order_id: str, request: Request, access_token: Optional[str] = Cookie(None),
                              db: AsyncSession = Depends(get_db_session)) -> Response:
    return await serve_panel("merchant", PANEL_ROOT / "merchant" / "order.html", request, access_token, db)


@router.get("/merchant/labels", include_in_schema=False)
async def merchant_labels_page(request: Request, access_token: Optional[str] = Cookie(None),
                               db: AsyncSession = Depends(get_db_session)) -> Response:
    return await serve_panel("merchant", PANEL_ROOT / "merchant" / "labels.html", request, access_token, db)


@router.get("/merchant/notifications", include_in_schema=False)
async def merchant_notifications_page(request: Request, access_token: Optional[str] = Cookie(None),
                                      db: AsyncSession = Depends(get_db_session)) -> Response:
    return await serve_panel("merchant", PANEL_ROOT / "merchant" / "notifications.html", request, access_token, db)


@router.get("/merchant/team", include_in_schema=False)
async def merchant_team_page(request: Request, access_token: Optional[str] = Cookie(None),
                             db: AsyncSession = Depends(get_db_session)) -> Response:
    return await serve_panel("merchant", PANEL_ROOT / "merchant" / "team.html", request, access_token, db)


@router.get("/merchant/company", include_in_schema=False)
async def merchant_company_page(request: Request, access_token: Optional[str] = Cookie(None),
                                db: AsyncSession = Depends(get_db_session)) -> Response:
    return await serve_panel("merchant", PANEL_ROOT / "merchant" / "company.html", request, access_token, db)


@router.get("/dispatcher", include_in_schema=False)
async def dispatcher_panel(
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    return await serve_panel("dispatcher", PANEL_ROOT / "dispatcher" / "index.html", request, access_token, db)


@router.get("/dispatcher/assets/{asset_path:path}", include_in_schema=False)
async def dispatcher_panel_asset(asset_path: str) -> Response:
    return await serve_panel_asset("dispatcher", asset_path)


@router.get("/fleet-manager", include_in_schema=False)
async def fleet_manager_panel(
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    file = PANEL_ROOT / "fleet-manager" / "index.html"
    return await serve_panel("fleet_manager", file, request, access_token, db)


@router.get("/fleet-manager/assets/{asset_path:path}", include_in_schema=False)
async def fleet_manager_panel_asset(asset_path: str) -> Response:
    return await serve_panel_asset("fleet_manager", asset_path)


@router.get("/driver", include_in_schema=False)
async def driver_panel(
    request: Request,
    access_token: Optional[str] = Cookie(None),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    return await serve_panel("driver", PANEL_ROOT / "driver" / "index.html", request, access_token, db)


@router.get("/driver/assets/{asset_path:path}", include_in_schema=False)
async def driver_panel_asset(asset_path: str) -> Response:
    return await serve_panel_asset("driver", asset_path)
