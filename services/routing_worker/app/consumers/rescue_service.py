"""Replan only a route's still-pending deliveries after a dispatcher rescue."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from geoalchemy2 import Geometry
from redis.asyncio import Redis
from sqlalchemy import cast, func, select

from db_models.models import Driver, Order, Route, RouteStatus, RouteStop, StopStatus, User, Vehicle, Warehouse
from services.routing_worker.app.consumers.dispatch_service import (
    _order_delivery_amount,
    _seconds,
    _validate_solution_accounting,
    _vroom_delivery_job,
    _vehicle_capacity,
)
from services.routing_worker.app.config import config
from services.routing_worker.app.database.connection import async_session_factory
from services.routing_worker.app.engines.osrm import OSRMClient
from services.routing_worker.app.engines.vroom import VROOMClient
from streaming.schemas.events import RouteRescueRequestedEvent


class RescueRequestRejected(Exception):
    """A stale or infeasible route rescue that should be reported and acked."""


def _split_arrived_stop(jobs: list[dict[str, Any]], at_order_id: str | None):
    """Keep a driver's current doorstep stop fixed while replanning later stops."""
    if not at_order_id:
        return None, jobs
    arrived = [job for job in jobs if str(job["order"].id) == at_order_id]
    if len(arrived) != 1:
        raise RescueRequestRejected("The driver's arrived stop is not pending on this route.")
    pinned = arrived[0]
    if pinned["stop"].sequence != min(job["stop"].sequence for job in jobs):
        raise RescueRequestRejected("The driver's arrived stop is not the next pending stop on this route.")
    return pinned, [job for job in jobs if job is not pinned]


def _rescue_vehicle_capacity(vehicle: Vehicle, pinned_order: Order | None) -> list[int]:
    capacity = _vehicle_capacity(vehicle)
    if pinned_order is None:
        return capacity
    reserved = _order_delivery_amount(pinned_order)
    if any(amount > limit for amount, limit in zip(reserved, capacity, strict=True)):
        raise RescueRequestRejected("The arrived parcel exceeds this vehicle's configured capacity.")
    return [limit - amount for amount, limit in zip(reserved, capacity, strict=True)]


async def _published_route_event(session, route_id: uuid.UUID, redis_client: Redis) -> dict[str, Any] | None:
    rows = (await session.execute(
        select(Route, Driver, User, Vehicle, RouteStop, Order,
               func.ST_Y(cast(RouteStop.planned_location, Geometry)),
               func.ST_X(cast(RouteStop.planned_location, Geometry)))
        .join(Driver, Driver.user_id == Route.driver_id)
        .join(User, User.id == Driver.user_id)
        .join(Vehicle, Vehicle.id == Route.vehicle_id)
        .join(RouteStop, RouteStop.route_id == Route.id)
        .join(Order, Order.id == RouteStop.order_id)
        .where(Route.id == route_id, RouteStop.status == StopStatus.pending)
        .order_by(RouteStop.sequence)
    )).all()
    done_ids, failed_ids = await redis_client.smembers(f"fleet:route:{route_id}:done"), await redis_client.smembers(f"fleet:route:{route_id}:failed")
    terminal_ids = done_ids | failed_ids
    rows = [row for row in rows if str(row[4].order_id) not in terminal_ids]
    if not rows:
        return None
    route, driver, user, vehicle, *_ = rows[0]
    driver_state = await redis_client.hgetall(f"fleet:driver:active:{driver.user_id}")
    arrived_order_id = (
        driver_state.get("at_order_id")
        if driver_state.get("current_route_id") == str(route_id)
        else None
    )
    stops = []
    for _route, _driver, _user, _vehicle, stop, _order, latitude, longitude in rows:
        item = {
            "order_id": str(stop.order_id), "sequence": stop.sequence,
            "lat": float(latitude), "lng": float(longitude),
        }
        if str(stop.order_id) != arrived_order_id:
            item["eta"] = stop.planned_arrival_at.isoformat()
        stops.append(item)
    return {
        "event_id": str(uuid.uuid4()), "event_type": "route.published",
        "route_id": str(route.id), "version": route.version, "status": route.status.value,
        "warehouse_id": str(route.warehouse_id),
        "vehicle_id": str(vehicle.id), "vehicle_registration": vehicle.registration_number,
        "driver_id": str(driver.user_id), "driver_name": user.full_name,
        "stops": stops,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


async def replan_rescue(fields: dict[str, str], redis_client: Redis) -> dict[str, Any]:
    event = RouteRescueRequestedEvent.model_validate(fields)
    route_id = uuid.UUID(event.route_id)
    async with async_session_factory() as session:
        route = await session.scalar(select(Route).where(Route.id == route_id).with_for_update())
        if route is None or route.status not in {RouteStatus.planned, RouteStatus.in_progress}:
            raise RescueRequestRejected("Route is no longer active.")
        if route.version != event.expected_version:
            if route.version > event.expected_version:
                published = await _published_route_event(session, route_id, redis_client)
                if published:
                    return published
            raise RescueRequestRejected("Route version changed before rescue processing.")
        warehouse_row = (await session.execute(
            select(Warehouse, func.ST_Y(cast(Warehouse.location, Geometry)),
                   func.ST_X(cast(Warehouse.location, Geometry)))
            .where(Warehouse.id == route.warehouse_id)
        )).one_or_none()
        if warehouse_row is None:
            raise RescueRequestRejected("Route warehouse is unavailable.")
        _warehouse, warehouse_lat, warehouse_lng = warehouse_row
        driver_row = (await session.execute(
            select(Driver, User, Vehicle)
            .join(User, User.id == Driver.user_id)
            .join(Vehicle, Vehicle.id == route.vehicle_id)
            .where(Driver.user_id == route.driver_id)
        )).one_or_none()
        if driver_row is None:
            raise RescueRequestRejected("Route driver or vehicle is unavailable.")
        driver, user, vehicle = driver_row
        stop_rows = (await session.execute(
            select(RouteStop, Order, func.ST_Y(cast(RouteStop.planned_location, Geometry)),
                   func.ST_X(cast(RouteStop.planned_location, Geometry)))
            .join(Order, Order.id == RouteStop.order_id)
            .where(RouteStop.route_id == route_id)
            .order_by(RouteStop.sequence)
            .with_for_update(of=RouteStop)
        )).all()
        done_ids, failed_ids = await redis_client.smembers(f"fleet:route:{route_id}:done"), await redis_client.smembers(f"fleet:route:{route_id}:failed")
        terminal_ids = done_ids | failed_ids
        pending_rows = [
            row for row in stop_rows
            if row[0].status == StopStatus.pending and str(row[0].order_id) not in terminal_ids
        ]
        if not pending_rows:
            raise RescueRequestRejected("Route has no remaining pending stops.")
        old_version = route.version
        route_snapshot = {
            "route": route, "driver": driver, "user": user, "vehicle": vehicle,
            "pending": [
                {"stop": stop, "order": order, "lat": float(lat), "lng": float(lng)}
                for stop, order, lat, lng in pending_rows
            ],
            "warehouse_point": (float(warehouse_lng), float(warehouse_lat)),
            "terminal_stop_count": len(stop_rows) - len(pending_rows),
        }

    driver_hash = await redis_client.hgetall(f"fleet:driver:active:{route_snapshot['driver'].user_id}")
    current_route_id = driver_hash.get("current_route_id") or ""
    if current_route_id and current_route_id != str(route_id):
        raise RescueRequestRejected("The driver's live state is attached to a different route.")
    if driver_hash.get("at_order_id") and current_route_id != str(route_id):
        raise RescueRequestRejected("The driver's arrived-stop state is not attached to this route.")
    try:
        start_point = (float(driver_hash["lng"]), float(driver_hash["lat"]))
        last_ping_score = float(driver_hash["last_ping_score"])
    except (KeyError, TypeError, ValueError):
        raise RescueRequestRejected("A current driver GPS location is required to replan this route.")
    if not (-180 <= start_point[0] <= 180 and -90 <= start_point[1] <= 90):
        raise RescueRequestRejected("The driver's latest GPS point is invalid.")
    if datetime.now(timezone.utc).timestamp() - last_ping_score > config.driver_location_max_age_seconds:
        raise RescueRequestRejected("The driver's GPS location is stale; wait for a fresh location update.")

    pinned_stop, jobs = _split_arrived_stop(
        route_snapshot["pending"], driver_hash.get("at_order_id"),
    )
    if not jobs:
        raise RescueRequestRejected("The arrived stop is the route's only remaining stop; there is nothing to replan.")
    warehouse_point = route_snapshot["warehouse_point"]
    coordinates = [
        start_point,
        *((job["lng"], job["lat"]) for job in jobs),
        warehouse_point,
    ]
    warehouse_index = len(coordinates) - 1
    matrix = await OSRMClient().get_table_matrix(coordinates)
    job_by_id = {str(job["order"].id): index + 1 for index, job in enumerate(jobs)}
    vroom_jobs = []
    for job in jobs:
        order = job["order"]
        vroom_jobs.append(_vroom_delivery_job(order, job_by_id[str(order.id)]))
    shift_end = _seconds(event.shift_end)
    shift_start = max(int(datetime.now(timezone.utc).timestamp()), _seconds(event.requested_at))
    if shift_end <= shift_start:
        raise RescueRequestRejected("The route's remaining shift window has expired.")
    vehicle: Vehicle = route_snapshot["vehicle"]
    problem = {
        "jobs": vroom_jobs,
        "vehicles": [{
            "id": 1, "type": vehicle.type.value, "profile": "car",
            "start_index": 0, "end_index": warehouse_index,
            "capacity": _rescue_vehicle_capacity(
                vehicle, pinned_stop["order"] if pinned_stop else None,
            ),
            "time_window": [shift_start, shift_end],
        }],
        "matrices": {"car": matrix},
    }
    solution = await VROOMClient().solve_cvrptw(problem)
    _validate_solution_accounting(solution, job_by_id, {str(vehicle.id): 1})
    if solution["unassigned"]:
        raise RescueRequestRejected("VROOM could not fit all remaining stops before the shift ends.")
    routes = solution["routes"]
    if len(routes) != 1:
        raise RescueRequestRejected("VROOM did not return one complete route for the selected driver.")
    job_steps = [step for step in routes[0]["steps"] if step.get("type") == "job"]
    if len(job_steps) != len(jobs):
        raise RescueRequestRejected("VROOM returned an incomplete route plan.")
    order_by_index = {index: job["order"] for job in jobs for index in [job_by_id[str(job["order"].id)]]}
    scheduled: list[tuple[uuid.UUID, datetime, int, bool]] = []
    if pinned_stop is not None:
        scheduled.append((
            pinned_stop["order"].id,
            pinned_stop["stop"].planned_arrival_at,
            pinned_stop["stop"].sequence,
            True,
        ))
    next_sequence = route_snapshot["terminal_stop_count"] + (2 if pinned_stop else 1)
    for sequence, step in enumerate(job_steps, start=next_sequence):
        order = order_by_index.get(int(step.get("id", -1)))
        if order is None or step.get("arrival") is None:
            raise RescueRequestRejected("VROOM returned a stop without its scheduled arrival.")
        scheduled.append((
            order.id,
            datetime.fromtimestamp(float(step["arrival"]), tz=timezone.utc),
            sequence,
            False,
        ))
    scheduled.sort(key=lambda item: item[2])

    async with async_session_factory() as session:
        route = await session.scalar(select(Route).where(Route.id == route_id).with_for_update())
        if route is None or route.status not in {RouteStatus.planned, RouteStatus.in_progress} or route.version != old_version:
            raise RescueRequestRejected("Route changed while rescue optimization was running.")
        stop_ids = {job["stop"].id for job in jobs}
        if pinned_stop is not None:
            stop_ids.add(pinned_stop["stop"].id)
        stops = (await session.scalars(select(RouteStop).where(RouteStop.id.in_(stop_ids)).with_for_update())).all()
        stops_by_order = {stop.order_id: stop for stop in stops}
        for order_id, arrival, sequence, is_arrived in scheduled:
            stop = stops_by_order.get(order_id)
            if stop is None or stop.status != StopStatus.pending:
                raise RescueRequestRejected("A remaining stop changed while rescue optimization was running.")
            if not is_arrived:
                stop.sequence = sequence
                stop.planned_arrival_at = arrival
                stop.updated_at = datetime.now(timezone.utc)
        route.version += 1
        route.total_distance_m = int(round(routes[0]["distance"]))
        route.total_duration_s = int(round(routes[0]["duration"]))
        route.updated_at = datetime.now(timezone.utc)
        await session.commit()

    return {
        "event_id": str(uuid.uuid4()), "event_type": "route.published",
        "route_id": event.route_id, "version": old_version + 1,
        "status": route_snapshot["route"].status.value,
        "warehouse_id": str(route_snapshot["route"].warehouse_id),
        "vehicle_id": str(vehicle.id), "vehicle_registration": vehicle.registration_number,
        "driver_id": str(route_snapshot["driver"].user_id),
        "driver_name": route_snapshot["user"].full_name,
        "stops": [
            {
                "order_id": str(order_id), "sequence": sequence,
                "lat": next(job["lat"] for job in route_snapshot["pending"] if job["order"].id == order_id),
                "lng": next(job["lng"] for job in route_snapshot["pending"] if job["order"].id == order_id),
                **({"eta": arrival.isoformat()} if not is_arrived else {}),
            }
            for order_id, arrival, sequence, is_arrived in scheduled
        ],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
