"""Driver profile, vehicle, route, OTP, and proof-authorization APIs."""

from __future__ import annotations

import hmac
import logging
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID
import httpx

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from geoalchemy2 import Geometry
from pydantic import BaseModel, Field
from sqlalchemy import cast, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from db_models.models import (
    DeliveryProof, Driver, DriverStatus, Order, PackageScan, ProcessedEvent, Route,
    RouteStatus, RouteStop, StopStatus, User, Vehicle, VehicleType, Warehouse,
)
from services.core_api.app.config import config
from services.core_api.app.database.connection import get_db_session
from services.core_api.app.driver.dependencies import require_driver, require_same_origin
from streaming.client import get_redis_client

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/driver", tags=["Driver"])

_gateway_client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=5.0), follow_redirects=False)


async def close_gateway_client() -> None:
    await _gateway_client.aclose()


class VehicleRegistration(BaseModel):
    type: VehicleType
    registration_number: str = Field(min_length=1, max_length=100)
    max_weight_kg: Decimal = Field(gt=0, max_digits=10, decimal_places=3)
    max_volume_m3: Decimal = Field(gt=0, max_digits=10, decimal_places=4)


async def _forward_gateway(request: Request, path: str) -> Response:
    base = config.driver_gateway_url.rstrip("/")
    if not base:
        raise HTTPException(status_code=503, detail="Driver event service is not configured.")
    headers = {
        name: request.headers[name]
        for name in ("cookie", "authorization", "content-type", "origin", "referer")
        if name in request.headers
    }
    try:
        upstream = await _gateway_client.request(
            request.method, f"{base}/driver/{path}",
            content=await request.body(), headers=headers,
        )
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="Driver event service timed out.") from exc
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail="Driver event service is unavailable.") from exc
    return Response(
        content=upstream.content, status_code=upstream.status_code,
        headers={name: upstream.headers[name] for name in ("content-type", "cache-control") if name in upstream.headers},
    )


def _vehicle(vehicle: Vehicle | None) -> dict | None:
    if vehicle is None:
        return None
    return {
        "id": str(vehicle.id), "type": vehicle.type.value,
        "registration_number": vehicle.registration_number,
        "max_weight_kg": float(vehicle.max_weight_kg),
        "max_volume_m3": float(vehicle.max_volume_m3),
    }


def _route_query():
    return select(Route).options(
        joinedload(Route.warehouse), joinedload(Route.vehicle),
        selectinload(Route.stops).joinedload(RouteStop.order),
    )


async def _route_payload(db: AsyncSession, route: Route) -> dict:
    point_type = Geometry(geometry_type="POINT", srid=4326)
    ids = [stop.id for stop in route.stops]
    locations: dict[UUID, tuple[float, float]] = {}
    if ids:
        result = await db.execute(select(
            RouteStop.id,
            func.ST_Y(cast(RouteStop.planned_location, point_type)),
            func.ST_X(cast(RouteStop.planned_location, point_type)),
        ).where(RouteStop.id.in_(ids)))
        locations = {sid: (float(lat), float(lng)) for sid, lat, lng in result.all()}
    wh = await db.execute(select(
        func.ST_Y(cast(Warehouse.location, point_type)),
        func.ST_X(cast(Warehouse.location, point_type)),
    ).where(Warehouse.id == route.warehouse_id))
    wh_row = wh.one_or_none()
    pickup_scan_count = await db.scalar(select(func.count()).select_from(PackageScan).where(
        PackageScan.route_id == route.id, PackageScan.event_type == "pickup.confirmed",
    ))
    stops = []
    for stop in sorted(route.stops, key=lambda row: row.sequence):
        lat, lng = locations.get(stop.id, (None, None))
        order = stop.order
        stops.append({
            "route_stop_id": str(stop.id), "order_id": str(order.id),
            "sequence": stop.sequence, "status": stop.status.value,
            "order_status": order.status.value, "recipient_name": order.recipient_name,
            "recipient_phone": order.recipient_phone,
            "delivery_address": order.delivery_address,
            "tracking_token": order.tracking_token,
            "weight_kg": float(order.weight_kg), "volume_m3": float(order.volume_m3),
            "window_earliest": order.window_earliest.isoformat() if order.window_earliest else None,
            "window_latest": order.window_latest.isoformat() if order.window_latest else None,
            "planned_arrival_at": stop.planned_arrival_at.isoformat(),
            "arrived_at": stop.arrived_at.isoformat() if stop.arrived_at else None,
            "completed_at": stop.completed_at.isoformat() if stop.completed_at else None,
            "latitude": lat, "longitude": lng,
        })
    return {
        "route_id": str(route.id), "status": route.status.value,
        "version": route.version, "total_distance_m": route.total_distance_m,
        "total_duration_s": route.total_duration_s,
        "started_at": route.started_at.isoformat() if route.started_at else None,
        "completed_at": route.completed_at.isoformat() if route.completed_at else None,
        "warehouse": {
            "id": str(route.warehouse.id), "code": route.warehouse.code,
            "name": route.warehouse.name, "address": route.warehouse.address,
            "latitude": float(wh_row[0]) if wh_row and wh_row[0] is not None else None,
            "longitude": float(wh_row[1]) if wh_row and wh_row[1] is not None else None,
        },
        "vehicle": _vehicle(route.vehicle), "stops": stops,
        "pickup_confirmed": bool(pickup_scan_count),
    }


@router.get("/profile")
async def get_profile(driver: User = Depends(require_driver), db: AsyncSession = Depends(get_db_session)):
    profile = await db.scalar(select(Driver).options(joinedload(Driver.vehicle)).where(Driver.user_id == driver.id))
    if profile is None:
        raise HTTPException(status_code=404, detail="Driver profile not found.")
    return {
        "user_id": str(driver.id), "full_name": driver.full_name,
        "email": str(driver.email) if driver.email else None, "phone": driver.phone,
        "status": profile.status.value, "vehicle": _vehicle(profile.vehicle),
    }


@router.post("/vehicle", status_code=status.HTTP_201_CREATED)
async def register_vehicle(
    payload: VehicleRegistration,
    driver: User = Depends(require_driver),
    _: None = Depends(require_same_origin),
    db: AsyncSession = Depends(get_db_session),
):
    """Register and assign a vehicle using the fields defined by the platform schema."""
    vehicle_type = payload.type
    registration = payload.registration_number.strip().upper()
    weight = payload.max_weight_kg
    volume = payload.max_volume_m3
    if not registration:
        raise HTTPException(status_code=422, detail="Registration, weight, and volume must be valid positive values.")
    profile = await db.scalar(
        select(Driver).options(selectinload(Driver.vehicle))
        .where(Driver.user_id == driver.id).with_for_update()
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="Driver profile not found.")
    if profile.status == DriverStatus.on_route:
        raise HTTPException(status_code=409, detail="Vehicle cannot be changed while a route is in progress.")
    active_route = await db.scalar(select(Route.id).where(
        Route.driver_id == driver.id,
        Route.status.in_([RouteStatus.planned, RouteStatus.in_progress]),
    ).limit(1))
    if active_route:
        raise HTTPException(status_code=409, detail="Vehicle cannot be changed while a route is assigned.")
    previous_vehicle = profile.vehicle
    if previous_vehicle is not None:
        previous_vehicle.is_active = False
        previous_vehicle.updated_at = datetime.now(timezone.utc)
    vehicle = Vehicle(
        type=vehicle_type, registration_number=registration,
        max_weight_kg=weight, max_volume_m3=volume, is_active=True,
    )
    db.add(vehicle)
    profile.vehicle = vehicle
    profile.updated_at = datetime.now(timezone.utc)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="That registration number is already in use.") from exc
    return _vehicle(vehicle)


async def _build_dashboard_snapshot(driver: User, db: AsyncSession) -> dict:
    profile = await db.scalar(select(Driver).options(joinedload(Driver.vehicle)).where(Driver.user_id == driver.id))
    active = await db.scalars(_route_query().where(
        Route.driver_id == driver.id,
        Route.status.in_([RouteStatus.planned, RouteStatus.in_progress]),
    ).order_by(Route.created_at.desc()))
    history = await db.scalars(_route_query().where(
        Route.driver_id == driver.id,
        Route.status.in_([RouteStatus.completed, RouteStatus.cancelled]),
    ).order_by(Route.created_at.desc()).limit(20))
    active_routes = [await _route_payload(db, row) for row in active.unique().all()]
    history_rows = history.unique().all()
    history_routes = [await _route_payload(db, row) for row in history_rows]
    completed_stops = await db.scalar(select(func.count()).select_from(RouteStop).join(Route).where(
        Route.driver_id == driver.id, RouteStop.status == StopStatus.delivered,
    ))
    failed_stops = await db.scalar(select(func.count()).select_from(RouteStop).join(Route).where(
        Route.driver_id == driver.id, RouteStop.status == StopStatus.failed,
    ))
    total_history = await db.scalar(select(func.count()).select_from(Route).where(
        Route.driver_id == driver.id, Route.status.in_([RouteStatus.completed, RouteStatus.cancelled]),
    ))
    return {
        "driver": {"id": str(driver.id), "full_name": driver.full_name,
                   "status": profile.status.value if profile else "unknown",
                   "vehicle": _vehicle(profile.vehicle) if profile and profile.vehicle else None},
        "active_routes": active_routes, "history": history_routes,
        "history_has_more": int(total_history or 0) > len(history_routes),
        "stats": {"active_routes": len(active_routes), "completed_deliveries": int(completed_stops or 0),
                  "failed_deliveries": int(failed_stops or 0)},
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/dashboard")
async def dashboard(driver: User = Depends(require_driver), db: AsyncSession = Depends(get_db_session)):
    try:
        return await _build_dashboard_snapshot(driver, db)
    except Exception:
        logger.exception("Driver dashboard query failed for user_id=%s", driver.id)
        raise


@router.post("/availability")
async def set_availability(
    payload: dict,
    driver: User = Depends(require_driver),
    _: None = Depends(require_same_origin),
    db: AsyncSession = Depends(get_db_session),
):
    desired = payload.get("status")
    if desired not in {"available", "offline"}:
        raise HTTPException(status_code=422, detail="status must be available or offline.")
    profile = await db.scalar(select(Driver).where(Driver.user_id == driver.id).with_for_update())
    if profile is None:
        raise HTTPException(status_code=404, detail="Driver profile not found.")
    if profile.status not in {DriverStatus.available, DriverStatus.offline}:
        raise HTTPException(status_code=409, detail="Your driver status is managed by operations while pending, rejected, or on route.")
    active_route = await db.scalar(select(Route.id).where(
        Route.driver_id == driver.id, Route.status.in_([RouteStatus.planned, RouteStatus.in_progress]),
    ).limit(1))
    if desired == "offline" and active_route:
        raise HTTPException(status_code=409, detail="Complete or have dispatch remove your active route before going offline.")
    profile.status = DriverStatus(desired)
    profile.updated_at = datetime.now(timezone.utc)
    await db.commit()
    return {"status": profile.status.value}


@router.get("/history")
async def route_history(
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=50),
    driver: User = Depends(require_driver),
    db: AsyncSession = Depends(get_db_session),
):
    rows = await db.scalars(_route_query().where(
        Route.driver_id == driver.id,
        Route.status.in_([RouteStatus.completed, RouteStatus.cancelled]),
    ).order_by(Route.created_at.desc()).offset(offset).limit(limit + 1))
    result = list(rows.unique().all())
    has_more = len(result) > limit
    page = result[:limit]
    return {
        "items": [await _route_payload(db, row) for row in page],
        "next_offset": offset + len(page) if has_more else None,
    }


@router.post("/events", status_code=status.HTTP_202_ACCEPTED)
async def proxy_driver_event(request: Request, _: User = Depends(require_driver), __: None = Depends(require_same_origin)):
    """Keep browser calls same-origin while Driver Gateway owns event ingestion."""
    return await _forward_gateway(request, "events")


@router.post("/pod", status_code=status.HTTP_202_ACCEPTED)
async def proxy_driver_pod(request: Request, _: User = Depends(require_driver), __: None = Depends(require_same_origin)):
    """Forward the multipart body to the database-free storage Gateway."""
    return await _forward_gateway(request, "pod")


@router.get("/routes/{route_id}")
async def get_route(route_id: UUID, driver: User = Depends(require_driver), db: AsyncSession = Depends(get_db_session)):
    route = await db.scalar(_route_query().where(Route.id == route_id, Route.driver_id == driver.id))
    if route is None:
        raise HTTPException(status_code=404, detail="Route not found.")
    return await _route_payload(db, route)


@router.post("/routes/{route_id}/accept")
async def accept_route(route_id: UUID, driver: User = Depends(require_driver), _: None = Depends(require_same_origin), db: AsyncSession = Depends(get_db_session)):
    profile = await db.scalar(select(Driver).where(Driver.user_id == driver.id).with_for_update())
    route = await db.scalar(select(Route).where(Route.id == route_id, Route.driver_id == driver.id).with_for_update())
    if profile is None or route is None:
        raise HTTPException(status_code=404, detail="Assigned route not found.")
    if route.status == RouteStatus.in_progress and profile.status == DriverStatus.on_route:
        return await get_route(route_id, driver, db)
    if route.status != RouteStatus.planned or profile.status != DriverStatus.available:
        raise HTTPException(status_code=409, detail="Driver must be available and route must be planned.")
    if profile.vehicle_id != route.vehicle_id:
        raise HTTPException(status_code=409, detail="Assigned vehicle does not match this route.")
    now = datetime.now(timezone.utc)
    route.status = RouteStatus.in_progress
    route.started_at = now
    route.updated_at = now
    profile.status = DriverStatus.on_route
    profile.updated_at = now
    await db.commit()
    return await get_route(route_id, driver, db)


@router.get("/events/status")
async def event_status(event_id: list[UUID], response: Response, driver: User = Depends(require_driver), db: AsyncSession = Depends(get_db_session)):
    ids = list(dict.fromkeys(event_id))
    if not ids or len(ids) > 100:
        raise HTTPException(status_code=422, detail="Provide between 1 and 100 event IDs.")
    response.headers["Cache-Control"] = "no-store"
    redis = await get_redis_client()
    pipeline = redis.pipeline(transaction=False)
    for item in ids:
        pipeline.hgetall(f"driver:event:receipt:{item}")
    parsed_receipts = await pipeline.execute()
    missing_terminal_ids = [item for item, receipt in zip(ids, parsed_receipts) if not receipt]
    rows = {}
    if missing_terminal_ids:
        result = await db.scalars(select(ProcessedEvent).where(
            ProcessedEvent.event_id.in_(missing_terminal_ids), ProcessedEvent.driver_id == driver.id,
        ))
        rows = {row.event_id: row for row in result.all()}
    response_events = []
    for item, receipt in zip(ids, parsed_receipts):
        if receipt and receipt.get("driver_id") == str(driver.id):
            response_events.append({
                "event_id": str(item), "status": receipt.get("status", "pending"),
                "reject_reason": receipt.get("reject_reason") or None,
            })
        else:
            row = rows.get(item)
            response_events.append({
                "event_id": str(item), "status": row.status if row and row.status else "pending",
                "reject_reason": row.reject_reason if row else None,
            })
    return {"events": response_events}


@router.post("/routes/{route_id}/stops/{order_id}/verify-otp")
async def verify_delivery_otp(
    route_id: UUID, order_id: UUID, payload: dict,
    driver: User = Depends(require_driver), _: None = Depends(require_same_origin), db: AsyncSession = Depends(get_db_session),
):
    stop = await db.scalar(select(RouteStop).join(Route).where(
        Route.id == route_id, Route.driver_id == driver.id,
        Route.status == RouteStatus.in_progress, RouteStop.order_id == order_id,
        RouteStop.status == StopStatus.pending,
    ))
    if stop is None:
        raise HTTPException(status_code=404, detail="Open stop not found on your active route.")
    if not await _pickup_confirmed(db, route_id):
        raise HTTPException(status_code=409, detail="Confirm the warehouse pickup before verifying delivery.")
    supplied = str(payload.get("code", "")).strip()
    if len(supplied) != 6 or not supplied.isdigit():
        raise HTTPException(status_code=422, detail="Enter the six-digit customer code.")
    redis = await get_redis_client()
    key = f"delivery:verification:{order_id}"
    state = await redis.hgetall(key)
    expected = state.get("code")
    if not expected or state.get("status") == "completed":
        raise HTTPException(status_code=409, detail="Delivery verification is unavailable for this order.")
    attempts_key = f"delivery:verification:attempts:{order_id}:{driver.id}"
    attempts = await redis.incr(attempts_key)
    if attempts == 1:
        await redis.expire(attempts_key, 900)
    if attempts > 5:
        raise HTTPException(status_code=429, detail="Too many incorrect codes. Try again in 15 minutes.", headers={"Retry-After": str(await redis.ttl(attempts_key))})
    if not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=422, detail="Customer code does not match.")
    await redis.delete(attempts_key)
    await redis.hset(key, mapping={"verified_at": datetime.now(timezone.utc).isoformat(), "status": "verified"})
    return {"verified": True, "order_id": str(order_id)}


@router.post("/routes/{route_id}/stops/{order_id}/pod-authorize", status_code=status.HTTP_204_NO_CONTENT)
async def authorize_pod(route_id: UUID, order_id: UUID, driver: User = Depends(require_driver), _: None = Depends(require_same_origin), db: AsyncSession = Depends(get_db_session)):
    stop = await db.scalar(select(RouteStop).join(Route).where(
        Route.id == route_id, Route.driver_id == driver.id,
        Route.status == RouteStatus.in_progress, RouteStop.order_id == order_id,
        RouteStop.status == StopStatus.pending,
    ))
    if stop is None:
        raise HTTPException(status_code=404, detail="Open stop not found on your active route.")
    if not await _pickup_confirmed(db, route_id):
        raise HTTPException(status_code=409, detail="Confirm the warehouse pickup before uploading proof.")
    redis = await get_redis_client()
    state = await redis.hgetall(f"delivery:verification:{order_id}")
    if not state.get("verified_at") or state.get("status") == "completed":
        raise HTTPException(status_code=409, detail="Verify the customer's code before uploading proof.")


@router.get("/routes/{route_id}/stops/{order_id}/proof")
async def get_pod_status(route_id: UUID, order_id: UUID, driver: User = Depends(require_driver), db: AsyncSession = Depends(get_db_session)):
    stop = await db.scalar(select(RouteStop).join(Route).where(
        Route.id == route_id, Route.driver_id == driver.id, RouteStop.order_id == order_id,
    ))
    if stop is None:
        raise HTTPException(status_code=404, detail="Stop not found on your route.")
    pickup_confirmed = await _pickup_confirmed(db, route_id)
    photo_count = await db.scalar(select(func.count()).select_from(DeliveryProof).where(
        DeliveryProof.route_id == route_id, DeliveryProof.order_id == order_id,
        DeliveryProof.driver_id == driver.id, DeliveryProof.proof_type == "photo",
    ))
    redis = await get_redis_client()
    verification = await redis.hgetall(f"delivery:verification:{order_id}")
    return {
        "photo_count": int(photo_count or 0), "photos_required": 2,
        "otp_verified": bool(verification.get("verified_at")),
        "ready_to_complete": int(photo_count or 0) >= 2 and bool(verification.get("verified_at")) and pickup_confirmed,
        "pickup_confirmed": pickup_confirmed,
        "stop_status": stop.status.value,
    }
