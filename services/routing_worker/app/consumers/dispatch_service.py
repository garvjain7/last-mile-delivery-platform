"""Optimize dispatcher-selected batches with OSRM/VROOM and persist routes."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Any

from geoalchemy2 import Geometry
from sqlalchemy import cast, func, select

from db_models.models import (
    Driver, DriverStatus, Order, OrderEvent, OrderStatus, Route, RouteStatus,
    RouteStop, StopStatus, User, Vehicle, Warehouse,
)
from services.routing_worker.app.config import config
from services.routing_worker.app.database.connection import async_session_factory
from services.routing_worker.app.engines.osrm import OSRMClient
from services.routing_worker.app.engines.vroom import VROOMClient
from streaming.client import add_to_stream
from streaming.schemas.events import DispatchOptimizeRequestedEvent
from streaming.schemas.events import DispatchOptimizeCompletedEvent

logger = logging.getLogger(__name__)
_GRAMS_PER_KILOGRAM = Decimal("1000")
_CUBIC_CENTIMETRES_PER_CUBIC_METRE = Decimal("1000000")


class DispatchRequestRejected(Exception):
    """A stale or invalid dispatch request that should be acknowledged."""


def _seconds(value: str) -> int:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise DispatchRequestRejected("Dispatch shift values must be timezone-aware.")
    return int(parsed.timestamp())


def _vehicle_capacity(vehicle: Vehicle) -> list[int]:
    return [
        int((Decimal(str(vehicle.max_weight_kg)) * _GRAMS_PER_KILOGRAM).to_integral_value(rounding=ROUND_FLOOR)),
        int((Decimal(str(vehicle.max_volume_m3)) * _CUBIC_CENTIMETRES_PER_CUBIC_METRE).to_integral_value(rounding=ROUND_FLOOR)),
    ]


def _order_delivery_amount(order: Order) -> list[int]:
    """Convert persisted kg/m³ dimensions to conservative integer g/cm³ units."""
    return [
        int((Decimal(str(order.weight_kg)) * _GRAMS_PER_KILOGRAM).to_integral_value(rounding=ROUND_CEILING)),
        int((Decimal(str(order.volume_m3)) * _CUBIC_CENTIMETRES_PER_CUBIC_METRE).to_integral_value(rounding=ROUND_CEILING)),
    ]


def _vroom_delivery_job(order: Order, index: int) -> dict[str, Any]:
    """Build the common VROOM job shape used by dispatch and rescue solves."""
    item: dict[str, Any] = {
        "id": index,
        "location_index": index,
        "delivery": _order_delivery_amount(order),
        "service": config.default_stop_service_seconds,
    }
    if order.window_earliest and order.window_latest:
        item["time_windows"] = [[
            int(order.window_earliest.timestamp()), int(order.window_latest.timestamp()),
        ]]
    return item


async def _load_dispatch_data(event: DispatchOptimizeRequestedEvent) -> dict[str, Any]:
    order_ids = [uuid.UUID(value) for value in event.order_ids]
    vehicle_ids = [uuid.UUID(value) for value in event.vehicle_ids]
    warehouse_id = uuid.UUID(event.warehouse_id)
    async with async_session_factory() as session:
        warehouse_row = (await session.execute(
            select(
                Warehouse,
                func.ST_Y(cast(Warehouse.location, Geometry)),
                func.ST_X(cast(Warehouse.location, Geometry)),
            ).where(Warehouse.id == warehouse_id, Warehouse.is_active.is_(True))
        )).one_or_none()
        if warehouse_row is None:
            raise DispatchRequestRejected("The selected warehouse is no longer active.")
        warehouse, warehouse_lat, warehouse_lng = warehouse_row

        point = cast(Order.delivery_location, Geometry)
        order_rows = (await session.execute(
            select(Order, func.ST_Y(point), func.ST_X(point))
            .where(
                Order.id.in_(order_ids), Order.warehouse_id == warehouse_id,
                Order.status == OrderStatus.pending,
            )
            .order_by(Order.id)
            .with_for_update()
        )).all()
        if {order.id for order, _, _ in order_rows} != set(order_ids):
            raise DispatchRequestRejected("One or more selected orders are no longer pending at this warehouse.")

        vehicle_rows = (await session.execute(
            select(Driver, User, Vehicle)
            .join(User, User.id == Driver.user_id)
            .join(Vehicle, Vehicle.id == Driver.vehicle_id)
            .where(
                Vehicle.id.in_(vehicle_ids), Vehicle.is_active.is_(True),
                Driver.status == DriverStatus.available, User.is_active.is_(True),
                Driver.home_warehouse_id == warehouse_id,
            )
            .order_by(Vehicle.id)
            .with_for_update(of=Driver)
        )).all()
        if {vehicle.id for _, _, vehicle in vehicle_rows} != set(vehicle_ids):
            raise DispatchRequestRejected("One or more selected vehicles or drivers are no longer available.")

        active_drivers = set((await session.scalars(
            select(Route.driver_id).where(
                Route.driver_id.in_([driver.user_id for driver, _, _ in vehicle_rows]),
                Route.status.in_([RouteStatus.planned, RouteStatus.in_progress]),
            )
        )).all())
        if active_drivers:
            raise DispatchRequestRejected("A selected driver already has an active route.")

        return {
            "warehouse_id": warehouse.id,
            "warehouse_location": (float(warehouse_lng), float(warehouse_lat)),
            "orders": [
                {"model": order, "location": (float(lng), float(lat))}
                for order, lat, lng in order_rows
            ],
            "vehicles": [
                {"driver": driver, "user": user, "model": vehicle}
                for driver, user, vehicle in vehicle_rows
            ],
        }


async def _solve(event: DispatchOptimizeRequestedEvent, data: dict[str, Any]) -> dict[str, Any]:
    jobs = data["orders"]
    vehicles = data["vehicles"]
    coordinates = [data["warehouse_location"], *(job["location"] for job in jobs)]
    matrices = await OSRMClient().get_table_matrix(coordinates)
    job_indexes = {str(job["model"].id): index + 1 for index, job in enumerate(jobs)}
    vehicle_indexes = {
        str(item["model"].id): index + 1 for index, item in enumerate(vehicles)
    }

    vroom_jobs = []
    for job in jobs:
        order = job["model"]
        vroom_jobs.append(_vroom_delivery_job(order, job_indexes[str(order.id)]))

    shift_start, shift_end = _seconds(event.shift_start), _seconds(event.shift_end)
    if shift_end <= shift_start:
        raise DispatchRequestRejected("Dispatch shift end must be after shift start.")
    vroom_vehicles = []
    for item in vehicles:
        vehicle = item["model"]
        internal_id = vehicle_indexes[str(vehicle.id)]
        vroom_vehicles.append({
            "id": internal_id,
            "type": vehicle.type.value,
            # The configured OSRM endpoint exposes one driving profile. Vehicle
            # type still constrains multidimensional payload capacity in VROOM.
            "profile": "car",
            "start_index": 0,
            "end_index": 0,
            "capacity": _vehicle_capacity(vehicle),
            "time_window": [shift_start, shift_end],
        })

    solution = await VROOMClient().solve_cvrptw({
        "jobs": vroom_jobs,
        "vehicles": vroom_vehicles,
        "matrices": {"car": matrices},
    })
    _validate_solution_accounting(solution, job_indexes, vehicle_indexes)
    return {
        "solution": solution,
        "job_by_index": {index: job for job, index in job_indexes.items()},
        "vehicle_by_index": {index: vehicle for vehicle, index in vehicle_indexes.items()},
        "data": data,
        "event": event,
    }


def _validate_solution_accounting(
    solution: dict[str, Any],
    job_indexes: dict[str, int],
    vehicle_indexes: dict[str, int],
) -> None:
    """Fail loudly if VROOM omits, duplicates, or invents a job or vehicle."""
    requested_job_ids = set(job_indexes.values())
    selected_vehicle_ids = set(vehicle_indexes.values())
    accounted_job_ids: list[int] = []

    for route in solution["routes"]:
        vehicle_id = route.get("vehicle")
        if not isinstance(vehicle_id, int) or vehicle_id not in selected_vehicle_ids:
            raise RuntimeError("VROOM returned a route for an unselected vehicle.")
        for step in route["steps"]:
            if step.get("type") != "job":
                continue
            job_id = step.get("id")
            if not isinstance(job_id, int) or job_id not in requested_job_ids:
                raise RuntimeError("VROOM returned a route step for an unselected order.")
            accounted_job_ids.append(job_id)

    for unassigned in solution["unassigned"]:
        if not isinstance(unassigned, dict):
            raise RuntimeError("VROOM returned a malformed unassigned-order record.")
        job_id = unassigned.get("id")
        if not isinstance(job_id, int) or job_id not in requested_job_ids:
            raise RuntimeError("VROOM returned an unassigned record for an unselected order.")
        accounted_job_ids.append(job_id)

    if len(accounted_job_ids) != len(set(accounted_job_ids)):
        raise RuntimeError("VROOM accounted for a selected order more than once.")
    if set(accounted_job_ids) != requested_job_ids:
        missing = sorted(requested_job_ids - set(accounted_job_ids))
        extra = sorted(set(accounted_job_ids) - requested_job_ids)
        raise RuntimeError(f"VROOM result did not account for each selected order exactly once (missing={missing}, extra={extra}).")


async def _build_route_events(result: dict[str, Any]) -> list[dict[str, Any]]:
    event: DispatchOptimizeRequestedEvent = result["event"]
    solution = result["solution"]
    job_by_index = result["job_by_index"]
    vehicle_by_index = result["vehicle_by_index"]
    data = result["data"]
    route_events: list[dict[str, Any]] = []

    async with async_session_factory() as session:
        request_uuid = uuid.UUID(event.event_id)
        jobs_by_id = {int(job_index): uuid.UUID(order_id) for job_index, order_id in job_by_index.items()}
        vehicle_data = {item["model"].id: item for item in data["vehicles"]}
        assigned_orders: set[uuid.UUID] = set()

        locked_orders = (await session.scalars(
            select(Order).where(Order.id.in_(list(jobs_by_id.values())))
            .order_by(Order.id).with_for_update()
        )).all()
        if len(locked_orders) != len(jobs_by_id) or any(order.status != OrderStatus.pending for order in locked_orders):
            raise DispatchRequestRejected("Selected orders changed while VROOM was optimizing.")
        selected_drivers = [item["driver"].user_id for item in data["vehicles"]]
        locked_drivers = (await session.scalars(
            select(Driver).where(Driver.user_id.in_(selected_drivers))
            .order_by(Driver.user_id).with_for_update()
        )).all()
        if len(locked_drivers) != len(selected_drivers) or any(driver.status != DriverStatus.available for driver in locked_drivers):
            raise DispatchRequestRejected("A selected driver became unavailable during optimization.")
        active_driver_ids = set((await session.scalars(
            select(Route.driver_id).where(
                Route.driver_id.in_(selected_drivers),
                Route.status.in_([RouteStatus.planned, RouteStatus.in_progress]),
            )
        )).all())
        if active_driver_ids:
            raise DispatchRequestRejected("A selected driver received another active route during optimization.")

        for optimized in solution["routes"]:
            vehicle_index = int(optimized["vehicle"])
            vehicle_id = uuid.UUID(vehicle_by_index[vehicle_index])
            item = vehicle_data[vehicle_id]
            driver: Driver = item["driver"]
            user: User = item["user"]
            vehicle: Vehicle = item["model"]
            job_steps = [step for step in optimized["steps"] if step.get("type") == "job"]
            if not job_steps:
                continue
            route_id = uuid.uuid5(request_uuid, str(vehicle_id))
            route = Route(
                id=route_id,
                warehouse_id=data["warehouse_id"],
                driver_id=driver.user_id,
                vehicle_id=vehicle.id,
                status=RouteStatus.planned,
                version=1,
                total_distance_m=(int(round(optimized["distance"])) if optimized.get("distance") is not None else None),
                total_duration_s=(int(round(optimized["duration"])) if optimized.get("duration") is not None else None),
            )
            session.add(route)
            await session.flush()

            for sequence, step in enumerate(job_steps, start=1):
                order_id = jobs_by_id[int(step["id"])]
                if order_id in assigned_orders:
                    raise RuntimeError("VROOM assigned an order to more than one route.")
                assigned_orders.add(order_id)
                order = next(job["model"] for job in data["orders"] if job["model"].id == order_id)
                arrival_seconds = step.get("arrival")
                if arrival_seconds is None:
                    raise RuntimeError("VROOM route step did not include its scheduled arrival.")
                planned_arrival = datetime.fromtimestamp(float(arrival_seconds), tz=timezone.utc)
                stop = RouteStop(
                    route_id=route.id,
                    order_id=order.id,
                    sequence=sequence,
                    status=StopStatus.pending,
                    planned_location=order.delivery_location,
                    planned_arrival_at=planned_arrival,
                )
                session.add(stop)
                await session.flush()
                session.add(OrderEvent(
                    order_id=order.id,
                    from_status=order.status,
                    to_status=OrderStatus.assigned,
                    route_stop_id=stop.id,
                    actor_user_id=uuid.UUID(event.requested_by),
                    metadata_json={"dispatch_event_id": event.event_id},
                ))
                order.status = OrderStatus.assigned
                order.updated_at = datetime.now(timezone.utc)

        await session.commit()
        routes = (await session.scalars(
            select(Route).where(Route.id.in_([
                uuid.uuid5(request_uuid, vehicle_id) for vehicle_id in event.vehicle_ids
            ]))
        )).all()
        route_events = await _events_for_persisted_routes(session, routes)
    return route_events


async def _events_for_persisted_routes(session, routes: list[Route]) -> list[dict[str, Any]]:
    if not routes:
        return []
    route_ids = [route.id for route in routes if route.status in {RouteStatus.planned, RouteStatus.in_progress}]
    if not route_ids:
        return []
    rows = (await session.execute(
        select(Route, Driver, User, Vehicle, RouteStop, Order,
               func.ST_Y(cast(RouteStop.planned_location, Geometry)),
               func.ST_X(cast(RouteStop.planned_location, Geometry)))
        .join(Driver, Driver.user_id == Route.driver_id)
        .join(User, User.id == Driver.user_id)
        .join(Vehicle, Vehicle.id == Route.vehicle_id)
        .join(RouteStop, RouteStop.route_id == Route.id)
        .join(Order, Order.id == RouteStop.order_id)
        .where(Route.id.in_(route_ids), RouteStop.status == StopStatus.pending)
        .order_by(Route.id, RouteStop.sequence)
    )).all()
    grouped: dict[uuid.UUID, list[dict[str, Any]]] = {}
    metadata: dict[uuid.UUID, tuple[Route, User, Vehicle]] = {}
    for route, driver, user, vehicle, stop, order, latitude, longitude in rows:
        metadata[route.id] = (route, user, vehicle)
        grouped.setdefault(route.id, []).append({
            "order_id": str(order.id), "sequence": stop.sequence,
            "lat": float(latitude), "lng": float(longitude),
            "eta": stop.planned_arrival_at.isoformat(),
        })
    events = []
    for route_id, stops in grouped.items():
        route, user, vehicle = metadata[route_id]
        events.append({
            "event_id": str(uuid.uuid4()), "event_type": "route.published",
            "route_id": str(route.id), "version": route.version, "status": route.status.value,
            "warehouse_id": str(route.warehouse_id),
            "vehicle_id": str(vehicle.id), "vehicle_registration": vehicle.registration_number,
            "driver_id": str(route.driver_id), "driver_name": user.full_name,
            "stops": stops, "created_at": datetime.now(timezone.utc).isoformat(),
        })
    return events


async def optimize_dispatch_request(fields: dict[str, str]) -> dict[str, Any]:
    event = DispatchOptimizeRequestedEvent.model_validate(fields)
    candidate_ids = [
        uuid.uuid5(uuid.UUID(event.event_id), vehicle_id)
        for vehicle_id in event.vehicle_ids
    ]
    async with async_session_factory() as session:
        existing_routes = (await session.scalars(
            select(Route).where(Route.id.in_(candidate_ids))
        )).all()
        if existing_routes:
            # Route, stops and order transitions commit atomically. A committed
            # deterministic ID proves this command already completed persistence.
            route_events = await _events_for_persisted_routes(session, existing_routes)
        else:
            route_events = None
    if route_events is None:
        data = await _load_dispatch_data(event)
        result = await _solve(event, data)
        route_events = await _build_route_events(result)

    async with async_session_factory() as session:
        persisted_order_ids = (await session.scalars(
            select(RouteStop.order_id).where(RouteStop.route_id.in_(candidate_ids))
        )).all()
    requested_ids = set(event.order_ids)
    assigned_order_ids = list(dict.fromkeys(
        str(order_id) for order_id in persisted_order_ids if str(order_id) in requested_ids
    ))
    assigned_set = set(assigned_order_ids)
    completion = DispatchOptimizeCompletedEvent(
        event_id=str(uuid.uuid4()),
        request_event_id=event.event_id,
        assigned_order_ids=assigned_order_ids,
        unassigned_order_ids=[order_id for order_id in event.order_ids if order_id not in assigned_set],
        route_ids=[route_event["route_id"] for route_event in route_events],
        completed_at=datetime.now(timezone.utc).isoformat(),
    ).model_dump(mode="json")
    return {"route_events": route_events, "completion": completion}
