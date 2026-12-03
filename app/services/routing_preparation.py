
from contextlib import asynccontextmanager
from decimal import Decimal, InvalidOperation
from math import ceil, isfinite
from typing import AsyncIterator, Mapping
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal


def _valid_coordinates(latitude: object, longitude: object) -> bool:
    if latitude is None or longitude is None:
        return False
    try:
        latitude_value = float(latitude)
        longitude_value = float(longitude)
    except (TypeError, ValueError, OverflowError):
        return False

    return (
        isfinite(latitude_value)
        and isfinite(longitude_value)
        and -90 <= latitude_value <= 90
        and -180 <= longitude_value <= 180
        and not (latitude_value == 0 and longitude_value == 0)
    )


def _prepare_order(order: Mapping[str, object]) -> tuple[dict | None, str | None]:
    order_id = str(order["id"])
    latitude = order["latitude"]
    longitude = order["longitude"]
    weight_kg = order["weight_kg"]
    volume_m3 = order["volume_m3"]

    if not _valid_coordinates(latitude, longitude):
        return None, "invalid_delivery_coordinates"

    if (
        weight_kg is None
        or volume_m3 is None
        or weight_kg < 0
        or volume_m3 < 0
    ):
        return None, "invalid_order_load"

    window_latest = order["window_latest"]
    window_earliest = order["window_earliest"]
    job = {
        "order_id": order_id,
        "location": [longitude, latitude],
        "weight_grams": ceil(float(weight_kg) * 1000),
        "volume_cm3": ceil(float(volume_m3) * 1_000_000),
        "late_delivery": (
            window_latest is not None
            and window_latest.timestamp()
            < __import__("time").time()
        ),
        "time_window": None,
    }

    if (
        window_earliest is not None
        and window_latest is not None
        and window_latest.timestamp()
        >= __import__("time").time()
    ):
        job["time_window"] = {
            "earliest": window_earliest.isoformat(),
            "latest": window_latest.isoformat(),
        }

    return job, None


def _prepare_eligible_fleet(
    vehicle_rows: list[Mapping[str, object]],
    warehouses_by_id: Mapping[str, Mapping[str, object]],
) -> tuple[list[dict], list[dict]]:
    eligible_drivers = []
    vehicle_candidates = {}
    for row in vehicle_rows:
        vehicle_id = str(row["vehicle_id"])
        driver_id = str(row["driver_id"])
        home_warehouse_id = (
            str(row["home_warehouse_id"])
            if row["home_warehouse_id"] is not None else ""
        )
        home_warehouse = warehouses_by_id.get(home_warehouse_id)
        if home_warehouse is None:
            raise ValueError(
                f"Eligible vehicle {vehicle_id} has a missing or inactive "
                f"home warehouse ({home_warehouse_id or 'no ID'})."
            )
        if not home_warehouse["coordinates_valid"]:
            raise ValueError(
                f"Eligible vehicle {vehicle_id} has invalid depot coordinates "
                f"for home warehouse {home_warehouse_id}."
            )

        try:
            raw_weight_capacity = Decimal(str(row["max_weight_kg"]))
            raw_volume_capacity = Decimal(str(row["max_volume_m3"]))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(
                f"Eligible vehicle {vehicle_id} has invalid capacity values."
            ) from exc
        if (
            not raw_weight_capacity.is_finite()
            or not raw_volume_capacity.is_finite()
            or raw_weight_capacity <= 0
            or raw_volume_capacity <= 0
        ):
            raise ValueError(
                f"Eligible vehicle {vehicle_id} must have positive finite "
                "weight and volume capacities."
            )

        weight_capacity_grams = int(raw_weight_capacity * 1000)
        volume_capacity_cm3 = int(raw_volume_capacity * 1_000_000)
        if weight_capacity_grams <= 0 or volume_capacity_cm3 <= 0:
            raise ValueError(
                f"Eligible vehicle {vehicle_id} has a capacity that rounds "
                "to zero in routing units."
            )

        signature = (
            home_warehouse_id,
            raw_weight_capacity,
            raw_volume_capacity,
        )
        existing = vehicle_candidates.get(vehicle_id)
        if existing is not None:
            if existing["home_warehouse_id"] != home_warehouse_id:
                raise ValueError(
                    f"Physical vehicle {vehicle_id} has conflicting home "
                    "warehouses across its driver records."
                )
            if existing["capacity_signature"] != signature[1:]:
                raise ValueError(
                    f"Physical vehicle {vehicle_id} has conflicting weight "
                    "or volume capacities across its driver records."
                )
            existing["driver_ids"].append(driver_id)
        else:
            vehicle_candidates[vehicle_id] = {
                "home_warehouse_id": home_warehouse_id,
                "capacity_signature": signature[1:],
                "driver_ids": [driver_id],
                "vehicle_type": row["vehicle_type"],
                "capacity_weight_grams": weight_capacity_grams,
                "capacity_volume_cm3": volume_capacity_cm3,
                "max_weight_kg": float(raw_weight_capacity),
                "max_volume_m3": float(raw_volume_capacity),
            }

        eligible_drivers.append({
            "driver_id": driver_id,
            "vehicle_id": vehicle_id,
            "home_warehouse_id": home_warehouse_id,
            "home_warehouse_code": home_warehouse["code"],
        })

    vehicles = []
    for vehicle_id, candidate in sorted(vehicle_candidates.items()):
        home_warehouse = warehouses_by_id[candidate["home_warehouse_id"]]
        vehicles.append({
            "vehicle_id": vehicle_id,
            "driver_id": min(candidate["driver_ids"]),
            "home_warehouse_id": candidate["home_warehouse_id"],
            "home_warehouse_code": home_warehouse["code"],
            "home_warehouse_location": {
                "latitude": home_warehouse["latitude"],
                "longitude": home_warehouse["longitude"],
            },
            "vehicle_type": candidate["vehicle_type"],
            "max_weight_kg": candidate["max_weight_kg"],
            "max_volume_m3": candidate["max_volume_m3"],
            "capacity_weight_grams": candidate["capacity_weight_grams"],
            "capacity_volume_cm3": candidate["capacity_volume_cm3"],
        })

    eligible_drivers.sort(key=lambda driver: driver["driver_id"])
    return eligible_drivers, vehicles


@asynccontextmanager
async def _session_scope(
    session: AsyncSession | None,
) -> AsyncIterator[AsyncSession]:
    if session is not None:
        yield session
        return

    async with AsyncSessionLocal() as owned_session:
        yield owned_session


async def prepare_routing_inputs(
    warehouse_id: UUID,
    max_orders: int = 100,
    offset: int = 0,
    *,
    session: AsyncSession | None = None,
) -> dict:
    """
    Read pending orders and dispatch-ready vehicles
    for routing preparation.

    This function does not modify database records.
    """

    if not 1 <= max_orders <= 200:
        raise ValueError("max_orders must be between 1 and 200.")
    if offset < 0:
        raise ValueError("offset must be non-negative.")

    async with _session_scope(session) as session:

        # 1. Confirm that the warehouse exists and is active.
        warehouse_result = await session.execute(
            text(
                """
                SELECT
                id,
                code,
                name,
                is_active,
                ST_Y(location::geometry) AS latitude,
                ST_X(location::geometry) AS longitude
                FROM public.warehouses
                WHERE id = :warehouse_id
                """
            ),
            {"warehouse_id": warehouse_id},
        )

        warehouse = warehouse_result.mappings().first()

        if warehouse is None:
            return {
                "status": "warehouse_not_found_or_inactive",
                "warehouse_id": str(warehouse_id),
                "jobs": [],
                "vehicles": [],
            }

        if not warehouse["is_active"]:
            return {
                "status": "warehouse_inactive",
                "message": "Warehouse is inactive.",
                "warehouse_id": str(warehouse_id),
                "jobs": [],
                "vehicles": [],
            }

        # 2. Fetch pending orders and their routing information.
        order_result = await session.execute(
            text(
                """
                SELECT
                    id,
                    ST_Y(delivery_location::geometry) AS latitude,
                    ST_X(delivery_location::geometry) AS longitude,
                    weight_kg,
                    volume_m3,
                    window_earliest,
                    window_latest
                FROM public.orders
                WHERE warehouse_id = :warehouse_id
                  AND status::text = 'pending'
                ORDER BY created_at ASC, id ASC
                LIMIT :max_orders
                OFFSET :offset
                """
            ),
            {
                "warehouse_id": warehouse_id,
                "max_orders": max_orders,
                "offset": offset,
            },
        )

        orders = order_result.mappings().all()

        # 3. Find genuinely eligible drivers and vehicles.
        vehicle_result = await session.execute(
            text(
                """
                SELECT
                    d.user_id AS driver_id,
                    d.vehicle_id,
                    v.type AS vehicle_type,
                    v.max_weight_kg,
                    v.max_volume_m3
                FROM public.drivers AS d
                JOIN public.vehicles AS v
                  ON v.id = d.vehicle_id
                WHERE d.home_warehouse_id = :warehouse_id
                  AND d.status::text = 'available'
                  AND v.is_active = TRUE
                  AND v.max_weight_kg > 0
                  AND v.max_volume_m3 > 0
                  AND NOT EXISTS (
                      SELECT 1
                      FROM public.routes AS r
                      WHERE r.driver_id = d.user_id
                        AND r.status::text IN (
                            'planned',
                            'in_progress'
                        )
                  )
                ORDER BY d.user_id
                """
            ),
            {"warehouse_id": warehouse_id},
        )

        available_vehicles = vehicle_result.mappings().all()

    # 4. Validate orders and prepare their loads.
    jobs = []
    rejected_orders = []

    for order in orders:
        job, rejection_reason = _prepare_order(order)
        if rejection_reason:
            rejected_orders.append({
                "order_id": str(order["id"]),
                "reason": rejection_reason,
            })
        else:
            jobs.append(job)

    # 5. Convert vehicle capacities to integer units.
    # Vehicle capacities are rounded DOWN.
    vehicles = []

    for vehicle in available_vehicles:
        vehicles.append({
            "driver_id": str(vehicle["driver_id"]),
            "vehicle_id": str(vehicle["vehicle_id"]),
            "vehicle_type": vehicle["vehicle_type"],
            "capacity_weight_grams": int(
                float(vehicle["max_weight_kg"]) * 1000
            ),
            "capacity_volume_cm3": int(
                float(vehicle["max_volume_m3"]) * 1_000_000
            ),
        })

    return {
        "status": (
            "ready_for_payload_build"
            if jobs and vehicles
            else "missing_jobs_or_eligible_vehicles"
        ),
        "warehouse_location": {
        "latitude": float(warehouse["latitude"]),
        "longitude": float(warehouse["longitude"]),
        },
        "warehouse_id": str(warehouse_id),
        "warehouse_code": warehouse["code"],
        "orders_considered": len(orders),
        "jobs_prepared": len(jobs),
        "orders_rejected": rejected_orders,
        "vehicles_prepared": len(vehicles),
        "jobs": jobs,
        "vehicles": vehicles,
        "vehicle_availability_message": (
        "Eligible vehicles found."
        if vehicles
        else "No eligible vehicles available. "
            "Drivers may already have planned or in-progress routes."
        ),
        
        }
    

async def prepare_global_routing_inputs() -> dict:
    """Read and validate global routing inputs in one read-only snapshot."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(
                text(
                    "SET TRANSACTION "
                    "ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
            )

            warehouse_result = await session.execute(
                text(
                    """
                    SELECT
                        id,
                        code,
                        name,
                        is_active,
                        ST_Y(location::geometry) AS latitude,
                        ST_X(location::geometry) AS longitude
                    FROM public.warehouses
                    WHERE is_active = TRUE
                    ORDER BY code ASC, id ASC
                    """
                )
            )
            warehouse_rows = warehouse_result.mappings().all()

            order_result = await session.execute(
                text(
                    """
                    SELECT
                        o.id,
                        o.warehouse_id,
                        w.code AS warehouse_code,
                        o.created_at,
                        ST_Y(o.delivery_location::geometry) AS latitude,
                        ST_X(o.delivery_location::geometry) AS longitude,
                        o.weight_kg,
                        o.volume_m3,
                        o.window_earliest,
                        o.window_latest
                    FROM public.orders AS o
                    JOIN public.warehouses AS w
                      ON w.id = o.warehouse_id
                     AND w.is_active = TRUE
                    WHERE o.status::text = 'pending'
                    ORDER BY o.created_at ASC, o.id ASC
                    """
                )
            )
            order_rows = order_result.mappings().all()

            inactive_order_result = await session.execute(
                text(
                    """
                    SELECT
                        o.id,
                        o.warehouse_id
                    FROM public.orders AS o
                    JOIN public.warehouses AS w
                      ON w.id = o.warehouse_id
                    WHERE o.status::text = 'pending'
                      AND w.is_active = FALSE
                    ORDER BY o.created_at ASC, o.id ASC
                    """
                )
            )
            inactive_order_rows = inactive_order_result.mappings().all()

            vehicle_result = await session.execute(
                text(
                    """
                    SELECT
                        d.user_id AS driver_id,
                        d.vehicle_id,
                        d.home_warehouse_id,
                        v.type AS vehicle_type,
                        v.max_weight_kg,
                        v.max_volume_m3
                    FROM public.drivers AS d
                    JOIN public.vehicles AS v
                      ON v.id = d.vehicle_id
                    WHERE d.status::text = 'available'
                      AND v.is_active = TRUE
                      AND v.max_weight_kg > 0
                      AND v.max_volume_m3 > 0
                      AND NOT EXISTS (
                          SELECT 1
                          FROM public.drivers AS route_driver
                          JOIN public.routes AS r
                            ON r.driver_id = route_driver.user_id
                          WHERE route_driver.vehicle_id = v.id
                            AND r.status::text IN (
                                'planned',
                                'in_progress'
                            )
                      )
                    ORDER BY v.id ASC, d.user_id ASC
                    """
                )
            )
            vehicle_rows = vehicle_result.mappings().all()

    inactive_warehouse_orders = [
        {
            "order_id": str(row["id"]),
            "warehouse_id": str(row["warehouse_id"]),
            "reason": "warehouse_inactive",
        }
        for row in inactive_order_rows
    ]

    warehouses = []
    warehouses_by_id = {}
    for row in warehouse_rows:
        warehouse_id = str(row["id"])
        valid_depot = _valid_coordinates(row["latitude"], row["longitude"])
        warehouse = {
            "id": warehouse_id,
            "code": row["code"],
            "name": row["name"],
            "is_active": True,
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "coordinates_valid": valid_depot,
        }
        warehouses.append(warehouse)
        warehouses_by_id[warehouse_id] = warehouse

    pending_orders = []
    jobs = []
    rejected_orders = []
    for row in order_rows:
        job, rejection_reason = _prepare_order(row)
        warehouse_id = str(row["warehouse_id"])
        base_order = {
            "order_id": str(row["id"]),
            "warehouse_id": warehouse_id,
            "warehouse_code": row["warehouse_code"],
            "created_at": row["created_at"],
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "weight_kg": row["weight_kg"],
            "volume_m3": row["volume_m3"],
            "window_earliest": row["window_earliest"],
            "window_latest": row["window_latest"],
        }

        if job is None:
            rejected = {
                **base_order,
                "reason": rejection_reason,
            }
            rejected_orders.append(rejected)
            pending_orders.append({
                **rejected,
                "preparation_status": "rejected",
            })
            continue

        job.update({
            "warehouse_id": warehouse_id,
            "warehouse_code": row["warehouse_code"],
            "created_at": row["created_at"],
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "weight_kg": row["weight_kg"],
            "volume_m3": row["volume_m3"],
            "window_earliest": row["window_earliest"],
            "window_latest": row["window_latest"],
        })
        jobs.append(job)
        pending_orders.append({
            **base_order,
            "location": job["location"],
            "weight_grams": job["weight_grams"],
            "volume_cm3": job["volume_cm3"],
            "late_delivery": job["late_delivery"],
            "time_window": job["time_window"],
            "preparation_status": "prepared",
        })

    eligible_drivers, vehicles = _prepare_eligible_fleet(
        vehicle_rows,
        warehouses_by_id,
    )
    counts = {
        "active_warehouses": len(warehouses),
        "pending_orders": len(pending_orders),
        "inactive_warehouse_orders": len(inactive_warehouse_orders),
        "prepared_orders": len(jobs),
        "rejected_orders": len(rejected_orders),
        "eligible_drivers": len(eligible_drivers),
        "eligible_vehicles": len(vehicles),
    }
    return {
        "status": "global_preparation_complete",
        "warehouses": warehouses,
        "pending_orders": pending_orders,
        "inactive_warehouse_orders": inactive_warehouse_orders,
        "jobs": jobs,
        "eligible_drivers": eligible_drivers,
        "vehicles": vehicles,
        "rejected_orders": rejected_orders,
        "counts": counts,
    }


async def prepare_warehouse_trip_inputs(warehouse_id: UUID) -> dict:
    """Read every pending order and eligible vehicle for one warehouse."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(
                text(
                    "SET TRANSACTION "
                    "ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
            )

            warehouse_result = await session.execute(
                text(
                    """
                    SELECT
                        id,
                        code,
                        name,
                        is_active,
                        ST_Y(location::geometry) AS latitude,
                        ST_X(location::geometry) AS longitude
                    FROM public.warehouses
                    WHERE id = :warehouse_id
                    """
                ),
                {"warehouse_id": warehouse_id},
            )
            warehouse_row = warehouse_result.mappings().first()
            if warehouse_row is None:
                raise ValueError(f"Warehouse {warehouse_id} does not exist.")
            if warehouse_row["is_active"] is not True:
                raise ValueError(f"Warehouse {warehouse_id} is inactive.")

            warehouse = {
                "id": str(warehouse_row["id"]),
                "code": warehouse_row["code"],
                "name": warehouse_row["name"],
                "is_active": True,
                "latitude": warehouse_row["latitude"],
                "longitude": warehouse_row["longitude"],
                "coordinates_valid": _valid_coordinates(
                    warehouse_row["latitude"],
                    warehouse_row["longitude"],
                ),
            }
            if not warehouse["coordinates_valid"]:
                raise ValueError(
                    f"Warehouse {warehouse_id} has invalid depot coordinates."
                )

            order_result = await session.execute(
                text(
                    """
                    SELECT
                        o.id,
                        o.warehouse_id,
                        w.code AS warehouse_code,
                        o.created_at,
                        ST_Y(o.delivery_location::geometry) AS latitude,
                        ST_X(o.delivery_location::geometry) AS longitude,
                        o.weight_kg,
                        o.volume_m3,
                        o.window_earliest,
                        o.window_latest
                    FROM public.orders AS o
                    JOIN public.warehouses AS w
                      ON w.id = o.warehouse_id
                     AND w.is_active = TRUE
                    WHERE o.warehouse_id = :warehouse_id
                      AND o.status::text = 'pending'
                    ORDER BY o.created_at ASC, o.id ASC
                    """
                ),
                {"warehouse_id": warehouse_id},
            )
            order_rows = order_result.mappings().all()

            vehicle_result = await session.execute(
                text(
                    """
                    SELECT
                        d.user_id AS driver_id,
                        d.vehicle_id,
                        d.home_warehouse_id,
                        v.type AS vehicle_type,
                        v.max_weight_kg,
                        v.max_volume_m3
                    FROM public.drivers AS d
                    JOIN public.vehicles AS v
                      ON v.id = d.vehicle_id
                    WHERE d.home_warehouse_id = :warehouse_id
                      AND d.status::text = 'available'
                      AND v.is_active = TRUE
                      AND v.max_weight_kg > 0
                      AND v.max_volume_m3 > 0
                      AND NOT EXISTS (
                          SELECT 1
                          FROM public.drivers AS route_driver
                          JOIN public.routes AS r
                            ON r.driver_id = route_driver.user_id
                          WHERE route_driver.vehicle_id = v.id
                            AND r.status::text IN (
                                'planned',
                                'in_progress'
                            )
                      )
                    ORDER BY v.id ASC, d.user_id ASC
                    """
                ),
                {"warehouse_id": warehouse_id},
            )
            vehicle_rows = vehicle_result.mappings().all()

    warehouse_id_str = warehouse["id"]
    warehouses_by_id = {warehouse_id_str: warehouse}
    pending_orders = []
    jobs = []
    rejected_orders = []
    for row in order_rows:
        job, rejection_reason = _prepare_order(row)
        base_order = {
            "order_id": str(row["id"]),
            "warehouse_id": warehouse_id_str,
            "warehouse_code": warehouse["code"],
            "created_at": row["created_at"],
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "weight_kg": row["weight_kg"],
            "volume_m3": row["volume_m3"],
            "window_earliest": row["window_earliest"],
            "window_latest": row["window_latest"],
        }

        if job is None:
            rejected = {
                **base_order,
                "reason": rejection_reason,
            }
            rejected_orders.append(rejected)
            pending_orders.append({
                **rejected,
                "preparation_status": "rejected",
            })
            continue

        job.update({
            "warehouse_id": warehouse_id_str,
            "warehouse_code": warehouse["code"],
            "created_at": row["created_at"],
            "latitude": row["latitude"],
            "longitude": row["longitude"],
            "weight_kg": row["weight_kg"],
            "volume_m3": row["volume_m3"],
            "window_earliest": row["window_earliest"],
            "window_latest": row["window_latest"],
        })
        jobs.append(job)
        pending_orders.append({
            **base_order,
            "location": job["location"],
            "weight_grams": job["weight_grams"],
            "volume_cm3": job["volume_cm3"],
            "late_delivery": job["late_delivery"],
            "time_window": job["time_window"],
            "preparation_status": "prepared",
        })

    eligible_drivers, vehicles = _prepare_eligible_fleet(
        vehicle_rows,
        warehouses_by_id,
    )
    counts = {
        "pending_orders": len(pending_orders),
        "prepared_orders": len(jobs),
        "rejected_orders": len(rejected_orders),
        "eligible_drivers": len(eligible_drivers),
        "eligible_vehicles": len(vehicles),
    }
    return {
        "status": "warehouse_preparation_complete",
        "warehouses": [warehouse],
        "pending_orders": pending_orders,
        "inactive_warehouse_orders": [],
        "jobs": jobs,
        "eligible_drivers": eligible_drivers,
        "vehicles": vehicles,
        "rejected_orders": rejected_orders,
        "counts": counts,
    }
