from uuid import UUID

from sqlalchemy import text

from app.core.database import AsyncSessionLocal


async def get_dashboard_summary() -> dict:
    async with AsyncSessionLocal() as session:
        warehouse_result = await session.execute(
            text(
                """
                SELECT
                    id,
                    code,
                    name,
                    address,
                    ST_Y(location::geometry) AS latitude,
                    ST_X(location::geometry) AS longitude,
                    is_active
                FROM public.warehouses
                ORDER BY code
                """
            )
        )
        warehouses = [
            dict(row) for row in warehouse_result.mappings().all()
        ]

        counts_result = await session.execute(
            text(
                """
                SELECT
                    (
                        SELECT COUNT(*)
                        FROM public.orders
                        WHERE status::text = 'pending'
                    ) AS total_pending_orders,
                    (
                        SELECT COUNT(*)
                        FROM public.orders
                        WHERE status::text = 'pending'
                          AND delivery_location IS NOT NULL
                          AND ST_Y(delivery_location::geometry)
                              BETWEEN -90 AND 90
                          AND ST_X(delivery_location::geometry)
                              BETWEEN -180 AND 180
                          AND NOT (
                              ST_Y(delivery_location::geometry) = 0
                              AND ST_X(delivery_location::geometry) = 0
                          )
                    ) AS pending_orders_with_valid_coordinates,
                    (
                        SELECT COUNT(*)
                        FROM public.vehicles
                        WHERE is_active = TRUE
                    ) AS total_active_vehicles,
                    (
                        SELECT COUNT(*)
                        FROM public.drivers
                    ) AS total_drivers,
                    (
                        SELECT COUNT(*)
                        FROM public.drivers
                        WHERE status::text = 'available'
                    ) AS available_drivers
                """
            )
        )
        counts = dict(counts_result.mappings().one())

    return {
        "warehouses": warehouses,
        "total_warehouses": len(warehouses),
        **counts,
    }


async def get_warehouse_inventory(
    warehouse_id: UUID,
    order_limit: int,
    order_offset: int,
) -> dict | None:
    async with AsyncSessionLocal() as session:
        warehouse_result = await session.execute(
            text(
                """
                SELECT
                    id,
                    code,
                    name,
                    address,
                    ST_Y(location::geometry) AS latitude,
                    ST_X(location::geometry) AS longitude,
                    is_active
                FROM public.warehouses
                WHERE id = :warehouse_id
                """
            ),
            {"warehouse_id": warehouse_id},
        )
        warehouse_row = warehouse_result.mappings().first()
        if warehouse_row is None:
            return None

        order_counts_result = await session.execute(
            text(
                """
                SELECT
                    COUNT(*) AS total_pending_orders,
                    COUNT(*) FILTER (
                        WHERE delivery_location IS NOT NULL
                          AND ST_Y(delivery_location::geometry)
                              BETWEEN -90 AND 90
                          AND ST_X(delivery_location::geometry)
                              BETWEEN -180 AND 180
                          AND NOT (
                              ST_Y(delivery_location::geometry) = 0
                              AND ST_X(delivery_location::geometry) = 0
                          )
                          AND weight_kg IS NOT NULL
                          AND volume_m3 IS NOT NULL
                          AND weight_kg >= 0
                          AND volume_m3 >= 0
                    ) AS prepared_orders
                FROM public.orders
                WHERE warehouse_id = :warehouse_id
                  AND status::text = 'pending'
                """
            ),
            {"warehouse_id": warehouse_id},
        )
        order_counts = dict(order_counts_result.mappings().one())

        orders_result = await session.execute(
            text(
                """
                SELECT
                    id,
                    recipient_name,
                    delivery_address,
                    ST_Y(delivery_location::geometry) AS latitude,
                    ST_X(delivery_location::geometry) AS longitude,
                    weight_kg,
                    volume_m3,
                    window_earliest,
                    window_latest
                FROM public.orders
                WHERE warehouse_id = :warehouse_id
                  AND status::text = 'pending'
                ORDER BY created_at ASC, id
                LIMIT :order_limit
                OFFSET :order_offset
                """
            ),
            {
                "warehouse_id": warehouse_id,
                "order_limit": order_limit,
                "order_offset": order_offset,
            },
        )
        pending_orders = [
            dict(row) for row in orders_result.mappings().all()
        ]

        eligible_pairs_result = await session.execute(
            text(
                """
                SELECT
                    d.user_id AS driver_id,
                    d.status::text AS driver_status,
                    d.shift_start,
                    d.shift_end,
                    v.id AS vehicle_id,
                    v.type::text AS vehicle_type,
                    v.registration_number,
                    v.is_active,
                    v.max_weight_kg AS capacity_weight_kg,
                    v.max_volume_m3 AS capacity_volume_m3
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
                ORDER BY v.id, d.user_id
                """
            ),
            {"warehouse_id": warehouse_id},
        )
        eligible_pairs = eligible_pairs_result.mappings().all()

    drivers_by_vehicle: dict[UUID, list[dict]] = {}
    eligible_drivers = []
    for pair in eligible_pairs:
        driver = {
            "driver_id": pair["driver_id"],
            "status": pair["driver_status"],
            "shift_start": pair["shift_start"],
            "shift_end": pair["shift_end"],
            "vehicle_id": pair["vehicle_id"],
            "vehicle_type": pair["vehicle_type"],
            "registration_number": pair["registration_number"],
            "capacity_weight_kg": pair["capacity_weight_kg"],
            "capacity_volume_m3": pair["capacity_volume_m3"],
        }
        eligible_drivers.append(driver)
        drivers_by_vehicle.setdefault(pair["vehicle_id"], []).append(driver)

    eligible_vehicles = []
    seen_vehicles: set[UUID] = set()
    for pair in eligible_pairs:
        vehicle_id = pair["vehicle_id"]
        if vehicle_id in seen_vehicles:
            continue
        seen_vehicles.add(vehicle_id)
        eligible_vehicles.append({
            "vehicle_id": vehicle_id,
            "vehicle_type": pair["vehicle_type"],
            "registration_number": pair["registration_number"],
            "is_active": pair["is_active"],
            "capacity_weight_kg": pair["capacity_weight_kg"],
            "capacity_volume_m3": pair["capacity_volume_m3"],
            "drivers": drivers_by_vehicle[vehicle_id],
        })

    return {
        "warehouse": dict(warehouse_row),
        "pending_orders": pending_orders,
        "eligible_drivers": eligible_drivers,
        "eligible_vehicles": eligible_vehicles,
        **order_counts,
        "eligible_vehicle_count": len(eligible_vehicles),
        "order_limit": order_limit,
        "order_offset": order_offset,
    }
