import logging
from collections import Counter
from collections.abc import Mapping
from uuid import UUID

from app.services.global_trip_planning import (
    MAX_ORDERS_PER_TRIP,
    plan_global_trips,
)
from app.services.routing_optimization import preview_route_optimization
from app.services.routing_preparation import prepare_global_routing_inputs

logger = logging.getLogger(__name__)

_ENGINE_KEYS = (
    "ortools_distance_only",
    "ortools_hybrid",
    "vroom",
)


def _records(data: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    value = data.get(key)
    if not isinstance(value, list) or any(
        not isinstance(record, Mapping) for record in value
    ):
        raise ValueError(f"Global routing data field '{key}' is invalid.")
    return value


def _record_id(record: Mapping[str, object], key: str, label: str) -> str:
    value = record.get(key)
    if value is None or not str(value).strip():
        raise ValueError(f"{label} is missing {key}.")
    return str(value)


def _unique_records(
    records: list[Mapping[str, object]],
    key: str,
    label: str,
) -> dict[str, Mapping[str, object]]:
    result = {}
    for record in records:
        record_id = _record_id(record, key, label)
        if record_id in result:
            raise ValueError(f"Duplicate {label} ID: {record_id}.")
        result[record_id] = record
    return result


def _same_location(first: object, second: object) -> bool:
    if not isinstance(first, Mapping) or not isinstance(second, Mapping):
        return False
    try:
        return (
            float(first["latitude"]) == float(second["latitude"])
            and float(first["longitude"]) == float(second["longitude"])
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _validated_trip_inputs(
    prepared: Mapping[str, object],
    plan: Mapping[str, object],
) -> tuple[list[dict], list[Mapping[str, object]], list[Mapping[str, object]]]:
    warehouses = _unique_records(
        _records(prepared, "warehouses"),
        "id",
        "Active warehouse",
    )
    pending_orders = _unique_records(
        _records(prepared, "pending_orders"),
        "order_id",
        "Pending order",
    )
    jobs_by_id = _unique_records(
        _records(prepared, "jobs"),
        "order_id",
        "Prepared order",
    )
    rejected_by_id = _unique_records(
        _records(prepared, "rejected_orders"),
        "order_id",
        "Rejected order",
    )
    vehicles_by_id = _unique_records(
        _records(prepared, "vehicles"),
        "vehicle_id",
        "Eligible vehicle",
    )
    drivers_by_id = _unique_records(
        _records(prepared, "eligible_drivers"),
        "driver_id",
        "Eligible driver",
    )

    if set(jobs_by_id).intersection(rejected_by_id):
        raise ValueError("An order cannot be both prepared and rejected.")
    if set(jobs_by_id).union(rejected_by_id) != set(pending_orders):
        raise ValueError(
            "Global preparation does not account for every pending order."
        )

    trips = plan.get("trips")
    unassigned = plan.get("unassigned_orders")
    if not isinstance(trips, list) or not isinstance(unassigned, list):
        raise ValueError("Global trip plan is missing trips or unassigned orders.")
    if any(not isinstance(trip, Mapping) for trip in trips):
        raise ValueError("Global trip plan contains an invalid trip.")
    if any(not isinstance(order, Mapping) for order in unassigned):
        raise ValueError("Global trip plan contains an invalid unassigned order.")

    prepared_trips = []
    seen_trip_ids = set()
    seen_order_ids = set()
    trip_sequences_by_vehicle: dict[str, set[int]] = {}
    for trip in trips:
        trip_id = _record_id(trip, "trip_id", "Trip")
        if trip_id in seen_trip_ids:
            raise ValueError(f"Duplicate trip ID: {trip_id}.")
        seen_trip_ids.add(trip_id)

        vehicle_id = _record_id(trip, "vehicle_id", f"Trip {trip_id}")
        driver_id = _record_id(trip, "driver_id", f"Trip {trip_id}")
        home_id = _record_id(trip, "home_warehouse_id", f"Trip {trip_id}")
        vehicle = vehicles_by_id.get(vehicle_id)
        driver = drivers_by_id.get(driver_id)
        warehouse = warehouses.get(home_id)
        if vehicle is None:
            raise ValueError(f"Trip {trip_id} references an unknown vehicle.")
        if driver is None:
            raise ValueError(f"Trip {trip_id} references an ineligible driver.")
        if warehouse is None or warehouse.get("is_active") is not True:
            raise ValueError(f"Trip {trip_id} has no active home warehouse.")
        try:
            UUID(home_id)
        except ValueError as exc:
            raise ValueError(
                f"Trip {trip_id} has an invalid home warehouse ID."
            ) from exc
        if (
            str(driver.get("vehicle_id")) != vehicle_id
            or str(driver.get("home_warehouse_id")) != home_id
            or str(vehicle.get("home_warehouse_id")) != home_id
        ):
            raise ValueError(
                f"Trip {trip_id} vehicle, driver, and home warehouse do not match."
            )

        depot = {
            "latitude": warehouse.get("latitude"),
            "longitude": warehouse.get("longitude"),
        }
        trip_depot = trip.get("home_warehouse_location")
        if (
            not _same_location(trip_depot, depot)
            or not _same_location(vehicle.get("home_warehouse_location"), depot)
        ):
            raise ValueError(f"Trip {trip_id} has invalid home depot coordinates.")
        for endpoint_name in ("start", "end"):
            endpoint = trip.get(endpoint_name)
            if (
                not isinstance(endpoint, Mapping)
                or str(endpoint.get("warehouse_id")) != home_id
                or not _same_location(endpoint.get("location"), depot)
            ):
                raise ValueError(
                    f"Trip {trip_id} must start and end at its home warehouse."
                )

        order_ids = trip.get("order_ids")
        if not isinstance(order_ids, list) or not order_ids:
            raise ValueError(f"Trip {trip_id} has no assigned orders.")
        if len(order_ids) > MAX_ORDERS_PER_TRIP:
            raise ValueError(
                f"Trip {trip_id} exceeds the {MAX_ORDERS_PER_TRIP}-order limit."
            )
        sequence = trip.get("trip_sequence")
        if type(sequence) is not int or sequence < 1:
            raise ValueError(f"Trip {trip_id} has an invalid sequence number.")
        vehicle_sequences = trip_sequences_by_vehicle.setdefault(vehicle_id, set())
        if sequence in vehicle_sequences:
            raise ValueError(
                f"Vehicle {vehicle_id} has duplicate trip sequence {sequence}."
            )
        vehicle_sequences.add(sequence)
        order_ids = [str(order_id) for order_id in order_ids]
        if len(order_ids) != len(set(order_ids)):
            raise ValueError(f"Trip {trip_id} contains duplicate order IDs.")
        missing_ids = [order_id for order_id in order_ids if order_id not in jobs_by_id]
        if missing_ids:
            raise ValueError(
                f"Trip {trip_id} references unprepared orders: {missing_ids}."
            )
        repeated_ids = seen_order_ids.intersection(order_ids)
        if repeated_ids:
            raise ValueError(
                f"Orders occur in multiple trips: {sorted(repeated_ids)}."
            )
        seen_order_ids.update(order_ids)

        jobs = [jobs_by_id[order_id] for order_id in order_ids]
        job_loads = [
            (job.get("weight_grams"), job.get("volume_cm3"))
            for job in jobs
        ]
        if any(
            type(weight_load) is not int
            or type(volume_load) is not int
            or weight_load < 0
            or volume_load < 0
            for weight_load, volume_load in job_loads
        ):
            raise ValueError(f"Trip {trip_id} contains invalid order loads.")
        weight = sum(weight_load for weight_load, _ in job_loads)
        volume = sum(volume_load for _, volume_load in job_loads)
        weight_capacity = vehicle.get("capacity_weight_grams")
        volume_capacity = vehicle.get("capacity_volume_cm3")
        if (
            type(weight_capacity) is not int
            or type(volume_capacity) is not int
            or weight_capacity <= 0
            or volume_capacity <= 0
            or type(weight) is not int
            or type(volume) is not int
            or weight < 0
            or volume < 0
        ):
            raise ValueError(f"Trip {trip_id} has invalid load or capacity values.")
        if (
            trip.get("capacity_weight_grams") != weight_capacity
            or trip.get("capacity_volume_cm3") != volume_capacity
            or trip.get("total_weight_grams") != weight
            or trip.get("total_volume_cm3") != volume
        ):
            raise ValueError(f"Trip {trip_id} load or capacity data is inconsistent.")
        if weight > weight_capacity or volume > volume_capacity:
            raise ValueError(f"Trip {trip_id} exceeds vehicle capacity.")

        optimizer_vehicle = {
            "vehicle_id": vehicle_id,
            "driver_id": driver_id,
            "capacity_weight_grams": weight_capacity,
            "capacity_volume_cm3": volume_capacity,
        }
        prepared_trips.append({
            "trip": dict(trip),
            "jobs": jobs,
            "vehicle": optimizer_vehicle,
            "warehouse_id": home_id,
            "warehouse_location": depot,
        })

    for vehicle_id, sequences in trip_sequences_by_vehicle.items():
        if sequences != set(range(1, len(sequences) + 1)):
            raise ValueError(
                f"Vehicle {vehicle_id} trip sequences are not contiguous."
            )

    unassigned_by_id = _unique_records(
        unassigned,
        "order_id",
        "Unassigned order",
    )
    for order_id, order in unassigned_by_id.items():
        if order_id not in pending_orders:
            raise ValueError(f"Unassigned order {order_id} is not pending.")
        if order.get("status") not in ("unassigned", "rejected"):
            raise ValueError(
                f"Unassigned order {order_id} has an invalid accounting status."
            )
        if order.get("reason") is None or not str(order["reason"]).strip():
            raise ValueError(f"Unassigned order {order_id} has no reason.")
    if set(unassigned_by_id).intersection(seen_order_ids):
        raise ValueError("A planned order is also listed as unassigned.")
    if set(unassigned_by_id).union(seen_order_ids) != set(pending_orders):
        raise ValueError(
            "The global trip plan does not account for every pending order."
        )
    if {
        order_id for order_id, order in unassigned_by_id.items()
        if order.get("status") == "rejected"
    } != set(rejected_by_id):
        raise ValueError(
            "Trip-plan rejected orders do not match preparation rejections."
        )

    prepared_trips.sort(
        key=lambda item: (
            str(item["trip"]["vehicle_id"]),
            item["trip"]["trip_sequence"],
        )
    )
    return (
        prepared_trips,
        [
            order for order in unassigned
            if order["status"] == "unassigned"
        ],
        [
            order for order in unassigned
            if order["status"] == "rejected"
        ],
    )


def _validate_result_routes(
    trip_id: str,
    routes: list[Mapping[str, object]],
    expected_order_ids: list[str],
    expected_weight: int,
    expected_volume: int,
    depot_location: Mapping[str, object],
    vehicle: Mapping[str, object],
    engine: str,
) -> None:
    if len(routes) != 1:
        raise RuntimeError(
            f"{engine} did not return exactly one route for trip {trip_id}."
        )
    route = routes[0]
    if (
        str(route.get("vehicle_id")) != str(vehicle["vehicle_id"])
        or str(route.get("driver_id")) != str(vehicle["driver_id"])
    ):
        raise RuntimeError(
            f"{engine} returned the wrong vehicle or driver for trip {trip_id}."
        )
    stops = route.get("stops")
    if (
        not isinstance(stops, list)
        or len(stops) < 2
        or not isinstance(stops[0], Mapping)
        or not isinstance(stops[-1], Mapping)
        or stops[0].get("type") != "warehouse"
        or stops[-1].get("type") != "warehouse"
    ):
        raise RuntimeError(f"{engine} returned invalid stops for trip {trip_id}.")
    if engine == "VROOM" and any(
        isinstance(stop, Mapping) and "depot_endpoint" in stop
        for stop in stops[1:-1]
    ):
        raise RuntimeError(
            f"VROOM returned an unexpected depot step inside trip {trip_id}."
        )
    for stop, expected_endpoint in (
        (stops[0], "start"),
        (stops[-1], "end"),
    ):
        if engine == "VROOM":
            if stop.get("depot_endpoint") != expected_endpoint:
                raise RuntimeError(
                    f"VROOM returned an invalid {expected_endpoint} depot "
                    f"step for trip {trip_id}."
                )
            if "latitude" not in stop or "longitude" not in stop:
                raise RuntimeError(
                    f"VROOM returned no {expected_endpoint} depot coordinates "
                    f"for trip {trip_id}; its depot location cannot be verified."
                )
        if "latitude" in stop or "longitude" in stop:
            if not _same_location(stop, depot_location):
                raise RuntimeError(
                    f"{engine} returned a stop outside trip {trip_id}'s home depot."
                )
    actual_order_ids = [
        str(stop["order_id"])
        for stop in stops
        if isinstance(stop, Mapping)
        and stop.get("type") == "order"
        and stop.get("order_id") is not None
    ]
    if Counter(actual_order_ids) != Counter(expected_order_ids):
        raise RuntimeError(
            f"{engine} did not preserve trip {trip_id} orders exactly once."
        )
    assigned_weight = route.get("assigned_weight_grams")
    assigned_volume = route.get("assigned_volume_cm3")
    if (
        type(assigned_weight) is not int
        or type(assigned_volume) is not int
        or assigned_weight != expected_weight
        or assigned_volume != expected_volume
        or route.get("weight_capacity_grams")
        != vehicle["capacity_weight_grams"]
        or route.get("volume_capacity_cm3")
        != vehicle["capacity_volume_cm3"]
        or assigned_weight > vehicle["capacity_weight_grams"]
        or assigned_volume > vehicle["capacity_volume_cm3"]
    ):
        raise RuntimeError(
            f"{engine} returned loads beyond trip {trip_id} capacity."
        )


def _build_prepared_trip_input(trip_input: Mapping[str, object]) -> dict:
    trip = trip_input["trip"]
    jobs = trip_input["jobs"]
    return {
        "status": "ready_for_payload_build",
        "warehouse_location": dict(trip_input["warehouse_location"]),
        "orders_considered": len(jobs),
        "jobs_prepared": len(jobs),
        "orders_rejected": [],
        "vehicles_prepared": 1,
        "jobs": [dict(job) for job in jobs],
        "vehicles": [dict(trip_input["vehicle"])],
        "trip_id": trip["trip_id"],
    }


async def optimize_prepared_trip_plan(
    prepared: Mapping[str, object],
) -> dict:
    """Pack and optimize a prepared trip plan without writing records."""
    inactive_warehouse_orders = prepared.get("inactive_warehouse_orders", [])
    if not isinstance(inactive_warehouse_orders, list) or any(
        not isinstance(order, Mapping) for order in inactive_warehouse_orders
    ):
        raise ValueError(
            "Global preparation inactive warehouse orders are invalid."
        )
    inactive_warehouse_orders = _unique_records(
        inactive_warehouse_orders,
        "order_id",
        "Inactive-warehouse order",
    )
    pending_order_ids = {
        str(order["order_id"])
        for order in _records(prepared, "pending_orders")
    }
    if pending_order_ids.intersection(inactive_warehouse_orders):
        raise ValueError(
            "An order cannot be both active-pending and inactive-warehouse."
        )
    for order_id, order in inactive_warehouse_orders.items():
        if (
            order.get("reason") != "warehouse_inactive"
            or not order.get("warehouse_id")
        ):
            raise ValueError(
                f"Inactive-warehouse order {order_id} has invalid accounting data."
            )

    plan = plan_global_trips(prepared)
    trip_inputs, unassigned_orders, rejected_orders = _validated_trip_inputs(
        prepared,
        plan,
    )

    trip_results = []
    for trip_input in trip_inputs:
        trip = trip_input["trip"]
        trip_id = str(trip["trip_id"])
        order_ids = [str(order_id) for order_id in trip["order_ids"]]
        trip_weight = sum(job["weight_grams"] for job in trip_input["jobs"])
        trip_volume = sum(job["volume_cm3"] for job in trip_input["jobs"])
        prepared_trip = _build_prepared_trip_input(trip_input)
        optimizer_status = {engine: "not_run" for engine in _ENGINE_KEYS}
        errors = []
        optimization = None

        try:
            optimization = await preview_route_optimization(
                warehouse_id=UUID(trip_input["warehouse_id"]),
                max_orders=len(trip_input["jobs"]),
                offset=0,
                prepared_inputs=prepared_trip,
                vehicles_override=prepared_trip["vehicles"],
                capture_algorithm_errors=True,
                include_vroom_depot_coordinates=True,
            )
            if optimization.get("status") not in (
                "optimization_preview_ready",
                "optimization_preview_partial",
            ):
                raise RuntimeError(
                    "The routing pipeline did not return an optimization result."
                )
            algorithm_errors = optimization.get("algorithm_errors", {})
            for engine in _ENGINE_KEYS:
                optimizer_status[engine] = (
                    "failed" if engine in algorithm_errors else "completed"
                )
                if engine in algorithm_errors:
                    errors.append({
                        "stage": engine,
                        "message": str(algorithm_errors[engine]),
                    })

            if optimizer_status["ortools_hybrid"] == "completed":
                try:
                    _validate_result_routes(
                        trip_id,
                        optimization.get("ortools_routes", []),
                        order_ids,
                        trip_weight,
                        trip_volume,
                        trip_input["warehouse_location"],
                        trip_input["vehicle"],
                        "OR-Tools + GLS",
                    )
                except Exception as exc:
                    optimizer_status["ortools_hybrid"] = "failed"
                    errors.append({
                        "stage": "ortools_hybrid_validation",
                        "message": f"{type(exc).__name__}: {exc}",
                    })

            if optimizer_status["vroom"] == "completed":
                try:
                    _validate_result_routes(
                        trip_id,
                        optimization.get("vroom_routes", []),
                        order_ids,
                        trip_weight,
                        trip_volume,
                        trip_input["warehouse_location"],
                        trip_input["vehicle"],
                        "VROOM",
                    )
                    if optimization.get("vroom_unassigned_orders"):
                        raise RuntimeError(
                            "VROOM returned unassigned trip orders."
                        )
                except Exception as exc:
                    optimizer_status["vroom"] = "failed"
                    errors.append({
                        "stage": "vroom_validation",
                        "message": f"{type(exc).__name__}: {exc}",
                    })
        except Exception as exc:
            logger.exception("Global trip %s optimization failed.", trip_id)
            errors.append({
                "stage": "trip_optimization_pipeline",
                "message": f"{type(exc).__name__}: {exc}",
            })

        completed_engines = sum(
            status == "completed" for status in optimizer_status.values()
        )
        optimization_status = (
            "completed"
            if completed_engines == len(_ENGINE_KEYS)
            else "partial" if completed_engines else "failed"
        )
        trip_results.append({
            "trip_id": trip_id,
            "trip_sequence": trip["trip_sequence"],
            "vehicle_id": str(trip["vehicle_id"]),
            "driver_id": str(trip["driver_id"]),
            "home_warehouse_id": str(trip["home_warehouse_id"]),
            "home_warehouse_location": trip["home_warehouse_location"],
            "start": trip["start"],
            "end": trip["end"],
            "order_ids": order_ids,
            "order_warehouse_ids": trip["order_warehouse_ids"],
            "total_weight_grams": trip["total_weight_grams"],
            "total_volume_cm3": trip["total_volume_cm3"],
            "capacity_weight_grams": trip["capacity_weight_grams"],
            "capacity_volume_cm3": trip["capacity_volume_cm3"],
            "weight_utilization_percent": trip["weight_utilization_percent"],
            "volume_utilization_percent": trip["volume_utilization_percent"],
            "optimization_status": optimization_status,
            "optimizer_status": optimizer_status,
            "optimization_result": optimization,
            "errors": errors,
        })

    optimized_order_ids = []
    partially_optimized_order_ids = []
    optimization_failed_order_ids = []
    optimization_failures = []
    for result in trip_results:
        target = {
            "completed": optimized_order_ids,
            "partial": partially_optimized_order_ids,
            "failed": optimization_failed_order_ids,
        }[result["optimization_status"]]
        target.extend(result["order_ids"])
        if result["optimization_status"] != "completed":
            optimization_failures.append({
                "trip_id": result["trip_id"],
                "order_ids": result["order_ids"],
                "optimization_status": result["optimization_status"],
                "errors": result["errors"],
            })

    unassigned_order_ids = [
        str(order["order_id"]) for order in unassigned_orders
    ]
    rejected_order_ids = [
        str(order["order_id"]) for order in rejected_orders
    ]
    accounted_order_ids = (
        optimized_order_ids
        + partially_optimized_order_ids
        + optimization_failed_order_ids
        + unassigned_order_ids
        + rejected_order_ids
    )
    pending_order_ids = [
        str(order["order_id"])
        for order in _records(prepared, "pending_orders")
    ]
    if (
        len(pending_order_ids) != len(set(pending_order_ids))
        or Counter(accounted_order_ids) != Counter(pending_order_ids)
    ):
        raise RuntimeError(
            "Global optimization did not account for every pending order "
            "exactly once."
        )

    has_failures = bool(
        partially_optimized_order_ids or optimization_failed_order_ids
    )
    has_unassigned = bool(unassigned_orders or rejected_orders)
    return {
        "status": (
            "global_optimization_preview_partial"
            if has_failures or has_unassigned
            else "global_optimization_preview_ready"
        ),
        "planning_status": plan["status"],
        "warehouses": prepared["warehouses"],
        "trips": trip_results,
        "unassigned_orders": unassigned_orders,
        "rejected_orders": rejected_orders,
        "inactive_warehouse_orders": list(inactive_warehouse_orders.values()),
        "optimization_failures": optimization_failures,
        "order_coverage": {
            "pending_order_count": len(pending_order_ids),
            "active_pending_order_count": len(pending_order_ids),
            "accounted_order_count": len(accounted_order_ids),
            "exact_once": True,
            "optimized_order_ids": optimized_order_ids,
            "partially_optimized_order_ids": partially_optimized_order_ids,
            "optimization_failed_order_ids": optimization_failed_order_ids,
            "unassigned_order_ids": unassigned_order_ids,
            "rejected_order_ids": rejected_order_ids,
            "inactive_warehouse_order_count": len(inactive_warehouse_orders),
            "inactive_warehouse_order_ids": list(inactive_warehouse_orders),
        },
        "counts": {
            "active_warehouses": len(prepared["warehouses"]),
            "pending_orders": len(pending_order_ids),
            "inactive_warehouse_orders": len(inactive_warehouse_orders),
            "prepared_orders": len(prepared["jobs"]),
            "planned_trips": len(trip_results),
            "completed_trips": sum(
                trip["optimization_status"] == "completed"
                for trip in trip_results
            ),
            "partially_optimized_trips": sum(
                trip["optimization_status"] == "partial"
                for trip in trip_results
            ),
            "failed_trips": sum(
                trip["optimization_status"] == "failed"
                for trip in trip_results
            ),
            "unassigned_orders": len(unassigned_orders),
            "rejected_orders": len(rejected_orders),
        },
    }


async def preview_global_trip_optimization() -> dict:
    """Prepare, pack, and optimize every feasible global trip without writes."""
    prepared = await prepare_global_routing_inputs()
    return await optimize_prepared_trip_plan(prepared)
