"""Role-gated read model for the operations dashboard.

Core API owns Postgres access. Control Tower combines this durable snapshot
with Redis/WebSocket live state and never connects to Postgres itself.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
import json
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import JSONResponse
from geoalchemy2 import Geometry
from jose import JWTError
from pydantic import BaseModel, Field, model_validator
from redis.exceptions import RedisError
from sqlalchemy import cast, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db_models.models import (
    Driver, DriverStatus, Merchant, Order, OrderEvent, OrderStatus,
    Route, RouteStatus, RouteStop, User, Vehicle, Warehouse, WarehouseStaff,
)
from services.core_api.app.auth.security import decode_access_token
from services.core_api.app.config import config
from services.core_api.app.database.connection import get_db_session
from services.core_api.app.admin.security import csrf_check
from streaming.client import add_to_stream
from streaming.schemas.events import DispatchOptimizeRequestedEvent

router = APIRouter(prefix="/api/control-tower", tags=["Control Tower"])
logger = logging.getLogger(__name__)
_ALLOWED_ROLES = {"fleet_manager", "dispatcher", "admin"}
_RESCUE_ROLES = {"dispatcher", "admin"}


def _control_tower_http_base() -> str:
    configured = config.control_tower_api_url.strip().rstrip("/")
    if configured:
        return configured
    websocket_url = config.control_tower_ws_url.strip()
    if websocket_url:
        parsed = urlsplit(websocket_url)
        scheme = "https" if parsed.scheme == "wss" else "http"
        path = parsed.path.removesuffix("/ws/fleet").rstrip("/")
        return urlunsplit((scheme, parsed.netloc, path, "", "")).rstrip("/")
    return ""


def _control_tower_websocket_url() -> str:
    configured = config.control_tower_ws_url.strip()
    if not configured:
        return ""
    parsed = urlsplit(configured)
    if parsed.scheme not in {"ws", "wss"} or not parsed.netloc:
        return ""
    path = parsed.path or "/ws/fleet"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _trusted_web_origin(origin: str | None) -> bool:
    if not origin:
        return False
    actual, expected = urlsplit(origin), urlsplit(config.public_base_url)
    return (actual.scheme, actual.hostname, actual.port) == (expected.scheme, expected.hostname, expected.port)


class DispatchOptimizeRequest(BaseModel):
    warehouse_id: uuid.UUID
    order_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    vehicle_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    shift_start: datetime
    shift_end: datetime

    @model_validator(mode="after")
    def validate_dispatch_window_and_ids(self):
        if self.shift_start.tzinfo is None or self.shift_end.tzinfo is None:
            raise ValueError("Shift start and end must include a timezone.")
        if self.shift_end <= self.shift_start:
            raise ValueError("Shift end must be later than shift start.")
        if len(self.order_ids) != len(set(self.order_ids)):
            raise ValueError("Order IDs must be unique.")
        if len(self.vehicle_ids) != len(set(self.vehicle_ids)):
            raise ValueError("Vehicle IDs must be unique.")
        return self


class RouteRescueRequest(BaseModel):
    shift_end: datetime

    @model_validator(mode="after")
    def validate_shift_end(self):
        if self.shift_end.tzinfo is None:
            raise ValueError("Rescue shift end must include a timezone.")
        if self.shift_end <= datetime.now(timezone.utc):
            raise ValueError("Rescue shift end must be in the future.")
        return self


@router.websocket("/ws/fleet")
async def proxy_fleet_websocket(websocket: WebSocket) -> None:
    """Proxy live updates through Core API so the HttpOnly login cookie stays same-origin."""
    if not _trusted_web_origin(websocket.headers.get("origin")):
        await websocket.close(code=4403, reason="Untrusted Origin")
        return
    token = websocket.cookies.get("access_token")
    try:
        claims = decode_access_token(token or "")
        roles = claims.get("roles", [])
        if not isinstance(roles, list) or not set(roles).intersection(_ALLOWED_ROLES):
            await websocket.close(code=4403, reason="Operations role required")
            return
    except (JWTError, ValueError, TypeError, AttributeError):
        await websocket.close(code=4401, reason="Authentication required")
        return

    upstream_url = _control_tower_websocket_url()
    if not upstream_url:
        await websocket.close(code=1013, reason="Control Tower WebSocket is not configured")
        return
    try:
        from websockets import connect as websocket_connect
    except ImportError:
        logger.error("The websockets package is required to proxy Control Tower live updates")
        await websocket.close(code=1013, reason="Control Tower WebSocket client is unavailable")
        return
    try:
        upstream = await websocket_connect(
            upstream_url,
            extra_headers={
                "Cookie": f"access_token={token}",
                "Origin": config.public_base_url.rstrip("/"),
            },
            open_timeout=5,
            close_timeout=2,
            ping_interval=None,
        )
    except Exception:
        logger.exception("Could not connect to Control Tower WebSocket service")
        await websocket.close(code=1013, reason="Control Tower is temporarily unavailable")
        return

    await websocket.accept()

    async def browser_to_control_tower() -> None:
        while True:
            await upstream.send(await websocket.receive_text())

    async def control_tower_to_browser() -> None:
        try:
            async for message in upstream:
                await websocket.send_text(message)
        except Exception as exc:
            close_code = getattr(exc, "code", 1011)
            try:
                await websocket.close(code=close_code if 1000 <= close_code <= 4999 else 1011)
            except WebSocketDisconnect:
                logger.debug("Browser disconnected before proxy close frame")
            raise

    tasks = {
        asyncio.create_task(browser_to_control_tower()),
        asyncio.create_task(control_tower_to_browser()),
    }
    try:
        _done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in _done:
            try:
                task.result()
            except WebSocketDisconnect:
                logger.debug("Browser disconnected from Control Tower WebSocket")
            except Exception:
                logger.debug("Control Tower WebSocket proxy task ended", exc_info=True)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await upstream.close()
async def require_operations_user(
    request: Request,
    access_token: Optional[str] = Cookie(None),
    authorization: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db_session),
) -> User:
    token = authorization.removeprefix("Bearer ") if authorization and authorization.startswith("Bearer ") else access_token
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    try:
        claims = decode_access_token(token)
        user_id = uuid.UUID(claims.get("sub", ""))
    except (JWTError, ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid or expired access token.")

    user = await db.scalar(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Active account required.")
    if user.locked_until is not None and user.locked_until > datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Account is temporarily locked.")
    role_names = {user_role.role.value for user_role in user.roles}
    if not role_names.intersection(_ALLOWED_ROLES):
        raise HTTPException(status_code=403, detail="Fleet manager, dispatcher, or admin role required.")
    request.state.operations_user_id = str(user.id)
    return user


@router.get("/snapshot")
async def get_operations_snapshot(
    _actor: User = Depends(require_operations_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    """Return a privacy-minimized durable snapshot for the single-region fleet."""
    actor_roles = {user_role.role.value for user_role in _actor.roles}
    warehouse_scope: Optional[set[uuid.UUID]] = None
    # Fleet managers are accountable for cross-warehouse capacity and fleet
    # health. Dispatchers stay scoped to the warehouses they are assigned to.
    if not actor_roles.intersection({"admin", "fleet_manager"}):
        assigned_ids = (await db.scalars(
            select(WarehouseStaff.warehouse_id).where(WarehouseStaff.user_id == _actor.id)
        )).all()
        warehouse_scope = set(assigned_ids)
        if not warehouse_scope:
            raise HTTPException(status_code=403, detail="No warehouse operations scope is assigned to this account.")

    warehouse_rows = (await db.execute(
        select(
            Warehouse,
            func.ST_Y(cast(Warehouse.location, Geometry)),
            func.ST_X(cast(Warehouse.location, Geometry)),
        ).where(Warehouse.id.in_(warehouse_scope) if warehouse_scope is not None else True)
        .order_by(Warehouse.code, Warehouse.id)
    )).all()
    warehouses = [row[0] for row in warehouse_rows]
    coordinates_by_warehouse = {
        warehouse.id: (float(latitude), float(longitude))
        for warehouse, latitude, longitude in warehouse_rows
    }
    counts_query = (
        select(Order.warehouse_id, Order.status, func.count(Order.id))
        .where(Order.warehouse_id.is_not(None))
        .group_by(Order.warehouse_id, Order.status)
    )
    if warehouse_scope is not None:
        counts_query = counts_query.where(Order.warehouse_id.in_(warehouse_scope))
    counts_rows = (await db.execute(counts_query)).all()
    counts_by_warehouse: dict[str, dict[str, int]] = {}
    for warehouse_id, status, count in counts_rows:
        counts_by_warehouse.setdefault(str(warehouse_id), {})[status.value] = int(count)

    drivers_rows = (await db.execute(
        select(Driver, User, Vehicle)
        .join(User, User.id == Driver.user_id)
        .outerjoin(Vehicle, Vehicle.id == Driver.vehicle_id)
        .where(
            User.is_active.is_(True),
            Driver.home_warehouse_id.in_(warehouse_scope) if warehouse_scope is not None else True,
        )
        .order_by(User.full_name, Driver.user_id)
    )).all()
    drivers = []
    for driver, user, vehicle in drivers_rows:
        drivers.append({
            "driver_id": str(driver.user_id), "driver_name": user.full_name,
            "availability_status": driver.status.value,
            "home_warehouse_id": str(driver.home_warehouse_id) if driver.home_warehouse_id else None,
            "vehicle": ({
                "vehicle_id": str(vehicle.id),
                "registration_number": vehicle.registration_number,
                "type": vehicle.type.value,
                "max_weight_kg": float(vehicle.max_weight_kg),
                "max_volume_m3": float(vehicle.max_volume_m3),
                "is_active": vehicle.is_active,
            } if vehicle else None),
        })

    route_query = (
        select(Route, Warehouse, User, Vehicle)
        .join(Warehouse, Warehouse.id == Route.warehouse_id)
        .join(User, User.id == Route.driver_id)
        .join(Vehicle, Vehicle.id == Route.vehicle_id)
        .where(Route.status.in_([RouteStatus.planned, RouteStatus.in_progress]))
        .order_by(Route.created_at.desc(), Route.id)
    )
    if warehouse_scope is not None:
        route_query = route_query.where(Route.warehouse_id.in_(warehouse_scope))
    route_rows = (await db.execute(route_query)).all()
    route_ids = [route.id for route, _, _, _ in route_rows]
    point = cast(RouteStop.planned_location, Geometry)
    stops_by_route: dict[uuid.UUID, list[dict]] = {route_id: [] for route_id in route_ids}
    if route_ids:
        stop_rows = (await db.execute(
            select(RouteStop, Order, func.ST_Y(point), func.ST_X(point))
            .join(Order, Order.id == RouteStop.order_id)
            .where(RouteStop.route_id.in_(route_ids))
            .order_by(RouteStop.route_id, RouteStop.sequence)
        )).all()
        for stop, order, latitude, longitude in stop_rows:
            stops_by_route[stop.route_id].append({
                "stop_id": str(stop.id), "order_id": str(order.id),
                "merchant_order_ref": order.merchant_order_ref,
                "sequence": stop.sequence, "status": stop.status.value,
                "order_status": order.status.value,
                "lat": float(latitude), "lng": float(longitude),
                "planned_arrival_at": stop.planned_arrival_at,
                "completed_at": stop.completed_at,
                "weight_kg": float(order.weight_kg), "volume_m3": float(order.volume_m3),
            })

    routes = []
    for route, warehouse, driver_user, vehicle in route_rows:
        stops = stops_by_route[route.id]
        routes.append({
            "route_id": str(route.id), "warehouse_id": str(warehouse.id),
            "warehouse_code": warehouse.code, "warehouse_name": warehouse.name,
            "driver_id": str(route.driver_id), "driver_name": driver_user.full_name,
            "vehicle_id": str(vehicle.id), "vehicle_registration": vehicle.registration_number,
            "status": route.status.value, "version": route.version,
            "total_distance_m": route.total_distance_m,
            "total_duration_s": route.total_duration_s,
            "started_at": route.started_at, "stops": stops,
            "total_weight_kg": round(sum(stop["weight_kg"] for stop in stops), 3),
            "total_volume_m3": round(sum(stop["volume_m3"] for stop in stops), 4),
        })

    queue_statuses = [OrderStatus.sent, OrderStatus.pending, OrderStatus.attempt_failed]
    queue_query = (
        select(Order, Warehouse, Merchant)
        .outerjoin(Warehouse, Warehouse.id == Order.warehouse_id)
        .join(Merchant, Merchant.id == Order.merchant_id)
        .where(Order.status.in_(queue_statuses))
        .order_by(Order.created_at, Order.id)
        .limit(250)
    )
    if warehouse_scope is not None:
        queue_query = queue_query.where(Order.warehouse_id.in_(warehouse_scope))
    queue_rows = (await db.execute(queue_query)).all()
    queue = [{
        "order_id": str(order.id), "merchant_order_ref": order.merchant_order_ref,
        "merchant_name": merchant.name,
        "warehouse_id": str(warehouse.id) if warehouse else None,
        "warehouse_code": warehouse.code if warehouse else None,
        "status": order.status.value,
        "weight_kg": float(order.weight_kg), "volume_m3": float(order.volume_m3),
        "window_earliest": order.window_earliest,
        "window_latest": order.window_latest, "created_at": order.created_at,
    } for order, warehouse, merchant in queue_rows]

    status_counts_query = select(Order.status, func.count(Order.id)).group_by(Order.status)
    if warehouse_scope is not None:
        status_counts_query = status_counts_query.where(Order.warehouse_id.in_(warehouse_scope))
    status_counts_rows = (await db.execute(status_counts_query)).all()
    order_counts = {status.value: int(count) for status, count in status_counts_rows}
    local_now = datetime.now(ZoneInfo(config.app_timezone))
    today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    delivered_query = select(func.count(OrderEvent.id)).join(Order, Order.id == OrderEvent.order_id).where(
        OrderEvent.to_status == OrderStatus.delivered,
        OrderEvent.occurred_at >= today_start,
    )
    if warehouse_scope is not None:
        delivered_query = delivered_query.where(Order.warehouse_id.in_(warehouse_scope))
    delivered_today = await db.scalar(delivered_query)

    return {
        "generated_at": datetime.now(timezone.utc),
        "capabilities": {
            "can_optimize_routes": bool(actor_roles.intersection({"dispatcher", "admin"})),
            "can_request_rescue": bool(actor_roles.intersection(_RESCUE_ROLES)),
            "can_receive_orders": bool(actor_roles.intersection(_ALLOWED_ROLES)),
        },
        "warehouses": [{
            "warehouse_id": str(warehouse.id), "code": warehouse.code,
            "name": warehouse.name, "address": warehouse.address,
            "is_active": warehouse.is_active,
            "orders_by_status": counts_by_warehouse.get(str(warehouse.id), {}),
            "lat": coordinates_by_warehouse[warehouse.id][0],
            "lng": coordinates_by_warehouse[warehouse.id][1],
        } for warehouse in warehouses],
        "drivers": drivers, "routes": routes, "dispatch_queue": queue,
        "order_counts": order_counts, "delivered_today": int(delivered_today or 0),
        "business_timezone": config.app_timezone,
    }


@router.post("/warehouse/orders/{order_id}/receive", dependencies=[Depends(csrf_check)])
async def receive_warehouse_order(
    order_id: uuid.UUID,
    actor: User = Depends(require_operations_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    """Record warehouse intake so a sent parcel becomes eligible for dispatch."""
    role_names = {user_role.role.value for user_role in actor.roles}
    actor_id = actor.id
    if db.in_transaction():
        await db.rollback()

    async with db.begin():
        order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found.")
        if order.warehouse_id is None:
            raise HTTPException(status_code=409, detail="Order has no assigned warehouse.")

        if "admin" not in role_names:
            assigned = await db.scalar(select(WarehouseStaff.user_id).where(
                WarehouseStaff.user_id == actor_id,
                WarehouseStaff.warehouse_id == order.warehouse_id,
            ))
            if assigned is None:
                raise HTTPException(status_code=403, detail="This account is not assigned to the order's warehouse.")

        if order.status == OrderStatus.pending:
            return {"order_id": str(order.id), "warehouse_id": str(order.warehouse_id),
                    "status": order.status.value, "already_received": True}
        if order.status != OrderStatus.sent:
            raise HTTPException(status_code=409, detail={
                "code": "INVALID_ORDER_STATE",
                "detail": "Only parcels sent by the merchant can be received at the warehouse.",
                "status": order.status.value,
            })

        updated_id = await db.scalar(
            update(Order)
            .where(Order.id == order.id, Order.status == OrderStatus.sent)
            .values(status=OrderStatus.pending, updated_at=func.now())
            .returning(Order.id)
        )
        if updated_id is None:
            raise HTTPException(status_code=409, detail="Order state changed before warehouse intake.")
        db.add(OrderEvent(
            order_id=order.id,
            from_status=OrderStatus.sent,
            to_status=OrderStatus.pending,
            actor_user_id=actor_id,
        ))
        await db.flush()

    return {"order_id": str(order_id), "warehouse_id": str(order.warehouse_id),
            "status": OrderStatus.pending.value, "already_received": False}


@router.post("/dispatch/optimize", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(csrf_check)])
async def request_route_optimization(
    payload: DispatchOptimizeRequest,
    actor: User = Depends(require_operations_user),
    db: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Validate a dispatcher batch and enqueue VROOM work; worker owns route writes."""
    roles = {user_role.role.value for user_role in actor.roles}
    if not roles.intersection({"dispatcher", "admin"}):
        raise HTTPException(status_code=403, detail="Only dispatchers and admins can assign routes.")

    if "admin" not in roles:
        warehouse_access = await db.scalar(select(WarehouseStaff.user_id).where(
            WarehouseStaff.user_id == actor.id,
            WarehouseStaff.warehouse_id == payload.warehouse_id,
        ))
        if warehouse_access is None:
            raise HTTPException(status_code=403, detail="This account is not assigned to the selected warehouse.")

    warehouse = await db.scalar(select(Warehouse).where(
        Warehouse.id == payload.warehouse_id, Warehouse.is_active.is_(True)
    ))
    if warehouse is None:
        raise HTTPException(status_code=404, detail="Active warehouse not found.")

    selected_orders = (await db.scalars(
        select(Order).where(
            Order.id.in_(payload.order_ids),
            Order.warehouse_id == payload.warehouse_id,
            Order.status == OrderStatus.pending,
        )
    )).all()
    if {order.id for order in selected_orders} != set(payload.order_ids):
        raise HTTPException(status_code=409, detail="Every selected order must be pending at the selected warehouse.")

    assigned_vehicle_rows = (await db.execute(
        select(Vehicle.id)
        .join(Driver, Driver.vehicle_id == Vehicle.id)
        .join(User, User.id == Driver.user_id)
        .where(
            Vehicle.id.in_(payload.vehicle_ids), Vehicle.is_active.is_(True),
            Driver.status == DriverStatus.available, User.is_active.is_(True),
            Driver.home_warehouse_id == payload.warehouse_id,
        )
    )).scalars().all()
    if set(assigned_vehicle_rows) != set(payload.vehicle_ids):
        raise HTTPException(status_code=409, detail="Every selected vehicle must be active and assigned to an available driver.")

    active_driver_ids = set((await db.scalars(
        select(Route.driver_id).where(Route.status.in_([RouteStatus.planned, RouteStatus.in_progress]))
    )).all())
    selected_driver_ids = set((await db.scalars(
        select(Driver.user_id).where(Driver.vehicle_id.in_(payload.vehicle_ids))
    )).all())
    if active_driver_ids.intersection(selected_driver_ids):
        raise HTTPException(status_code=409, detail="A selected driver already has an active route.")

    event = DispatchOptimizeRequestedEvent(
        event_id=str(uuid.uuid4()),
        warehouse_id=str(payload.warehouse_id),
        order_ids=[str(order_id) for order_id in payload.order_ids],
        vehicle_ids=[str(vehicle_id) for vehicle_id in payload.vehicle_ids],
        requested_by=str(actor.id),
        requested_at=datetime.now(timezone.utc).isoformat(),
        shift_start=payload.shift_start.astimezone(timezone.utc).isoformat(),
        shift_end=payload.shift_end.astimezone(timezone.utc).isoformat(),
    )
    try:
        await add_to_stream("orders_stream", {
            **event.model_dump(mode="json"),
            "order_ids": json.dumps(event.order_ids),
            "vehicle_ids": json.dumps(event.vehicle_ids),
        })
    except RedisError as exc:
        # Redis client errors must fail closed: don't report an accepted route job
        # unless it reached the durable stream.
        raise HTTPException(status_code=503, detail="Route optimization queue is unavailable.") from exc
    return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={
        "status": "queued", "event_id": event.event_id,
        "warehouse_id": event.warehouse_id,
        "order_count": len(event.order_ids), "vehicle_count": len(event.vehicle_ids),
    })


@router.post("/rescue/{route_id}", dependencies=[Depends(csrf_check)])
async def proxy_route_rescue(
    route_id: uuid.UUID,
    request: Request,
    payload: RouteRescueRequest,
    actor: User = Depends(require_operations_user),
    db: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Forward dispatcher rescue to the Redis-only Control Tower service."""
    roles = {user_role.role.value for user_role in actor.roles}
    if not roles.intersection(_RESCUE_ROLES):
        raise HTTPException(status_code=403, detail="Only dispatchers and admins can request route rescue.")
    route = await db.scalar(select(Route).where(Route.id == route_id))
    if route is None:
        raise HTTPException(status_code=404, detail="Route not found.")
    if "admin" not in roles:
        scope = await db.scalar(select(WarehouseStaff.user_id).where(
            WarehouseStaff.user_id == actor.id,
            WarehouseStaff.warehouse_id == route.warehouse_id,
        ))
        if scope is None:
            raise HTTPException(status_code=403, detail="This account is not assigned to the route's warehouse.")
    base_url = _control_tower_http_base()
    if not base_url:
        raise HTTPException(status_code=503, detail="Control Tower endpoint is not configured.")
    headers = {"Origin": config.public_base_url.rstrip("/")}
    token = request.cookies.get("access_token")
    authorization = request.headers.get("authorization", "")
    if authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ")
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    headers["Cookie"] = f"access_token={token}"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
            response = await client.post(
                f"{base_url}/rescue/{route_id}", headers=headers,
                json={"shift_end": payload.shift_end.astimezone(timezone.utc).isoformat()},
            )
    except httpx.RequestError as exc:
        logger.warning("Control Tower rescue service unavailable for route %s: %s", route_id, exc)
        raise HTTPException(status_code=503, detail="Control Tower is temporarily unavailable.") from exc
    try:
        payload = response.json()
    except ValueError:
        payload = {"detail": "Control Tower returned an invalid response."}
    return JSONResponse(status_code=response.status_code, content=payload)
