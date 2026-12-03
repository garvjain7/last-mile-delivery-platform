from collections.abc import Mapping, Sequence
from math import isfinite

MAX_ORDERS_PER_TRIP = 30


def _records(prepared: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    value = prepared.get(key)
    if not isinstance(value, list):
        raise ValueError(f"Global preparation field '{key}' must be a list.")
    if any(not isinstance(item, Mapping) for item in value):
        raise ValueError(f"Global preparation field '{key}' contains an invalid record.")
    return value


def _record_id(record: Mapping[str, object], key: str, label: str) -> str:
    value = record.get(key)
    if value is None or not str(value).strip():
        raise ValueError(f"{label} is missing {key}.")
    return str(value)


def _unique_by_id(
    records: Sequence[Mapping[str, object]],
    key: str,
    label: str,
) -> dict[str, Mapping[str, object]]:
    indexed = {}
    for record in records:
        record_id = _record_id(record, key, label)
        if record_id in indexed:
            raise ValueError(f"Duplicate {label} ID: {record_id}.")
        indexed[record_id] = record
    return indexed


def _valid_depot(location: object) -> bool:
    if not isinstance(location, Mapping):
        return False
    latitude = location.get("latitude")
    longitude = location.get("longitude")
    if latitude is None or longitude is None:
        return False
    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError, OverflowError):
        return False
    return (
        isfinite(latitude)
        and isfinite(longitude)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
        and not (latitude == 0 and longitude == 0)
    )


def _vehicle_driver_map(
    vehicles: Sequence[Mapping[str, object]],
    eligible_drivers: Sequence[Mapping[str, object]],
    warehouses_by_id: Mapping[str, Mapping[str, object]],
) -> dict[str, dict]:
    vehicle_rows = _unique_by_id(vehicles, "vehicle_id", "vehicle")
    drivers_by_id = {}
    drivers_by_vehicle: dict[str, set[str]] = {}

    for driver in eligible_drivers:
        driver_id = _record_id(driver, "driver_id", "Eligible driver")
        vehicle_id = _record_id(driver, "vehicle_id", "Eligible driver")
        home_id = _record_id(driver, "home_warehouse_id", "Eligible driver")
        if vehicle_id not in vehicle_rows:
            raise ValueError(
                f"Eligible driver {driver_id} references unknown vehicle {vehicle_id}."
            )
        if home_id not in warehouses_by_id:
            raise ValueError(
                f"Eligible driver {driver_id} has an inactive or unknown home warehouse."
            )

        previous = drivers_by_id.get(driver_id)
        driver_mapping = (vehicle_id, home_id)
        if previous is not None and previous != driver_mapping:
            raise ValueError(
                f"Eligible driver {driver_id} has conflicting vehicle or home records."
            )
        drivers_by_id[driver_id] = driver_mapping
        drivers_by_vehicle.setdefault(vehicle_id, set()).add(driver_id)

    vehicles_by_id = {}
    for vehicle_id, row in vehicle_rows.items():
        home_id = _record_id(row, "home_warehouse_id", "Vehicle")
        if home_id not in warehouses_by_id:
            raise ValueError(
                f"Vehicle {vehicle_id} has an inactive or unknown home warehouse."
            )
        location = row.get("home_warehouse_location")
        if not _valid_depot(location):
            raise ValueError(
                f"Vehicle {vehicle_id} has invalid home depot coordinates."
            )

        warehouse = warehouses_by_id[home_id]
        if (
            float(location["latitude"]) != float(warehouse["latitude"])
            or float(location["longitude"]) != float(warehouse["longitude"])
        ):
            raise ValueError(
                f"Vehicle {vehicle_id} depot coordinates do not match "
                f"home warehouse {home_id}."
            )

        weight_capacity = row.get("capacity_weight_grams")
        volume_capacity = row.get("capacity_volume_cm3")
        if (
            type(weight_capacity) is not int
            or type(volume_capacity) is not int
            or weight_capacity <= 0
            or volume_capacity <= 0
        ):
            raise ValueError(
                f"Vehicle {vehicle_id} must have positive integer capacities."
            )

        driver_ids = drivers_by_vehicle.get(vehicle_id, set())
        if not driver_ids:
            raise ValueError(
                f"Vehicle {vehicle_id} has no eligible driver records."
            )
        if any(drivers_by_id[driver_id][1] != home_id for driver_id in driver_ids):
            raise ValueError(
                f"Vehicle {vehicle_id} and its eligible drivers have conflicting "
                "home warehouses."
            )

        vehicles_by_id[vehicle_id] = {
            "vehicle_id": vehicle_id,
            "driver_id": min(driver_ids),
            "home_warehouse_id": home_id,
            "home_warehouse_location": {
                "latitude": location["latitude"],
                "longitude": location["longitude"],
            },
            "capacity_weight_grams": weight_capacity,
            "capacity_volume_cm3": volume_capacity,
            "eligible_driver_ids": sorted(driver_ids),
        }

    return vehicles_by_id


def _order_load(job: Mapping[str, object]) -> tuple[int, int]:
    order_id = _record_id(job, "order_id", "Prepared order")
    weight = job.get("weight_grams")
    volume = job.get("volume_cm3")
    if (
        type(weight) is not int
        or type(volume) is not int
        or weight < 0
        or volume < 0
    ):
        raise ValueError(
            f"Prepared order {order_id} must have non-negative integer loads."
        )
    return weight, volume


def _capacity_pressure(
    weight: int,
    volume: int,
    vehicles: Sequence[Mapping[str, object]],
) -> float:
    return min(
        max(
            weight / vehicle["capacity_weight_grams"],
            volume / vehicle["capacity_volume_cm3"],
        )
        for vehicle in vehicles
    )


def _validate_input_accounting(
    prepared: Mapping[str, object],
) -> tuple[
    dict[str, Mapping[str, object]],
    dict[str, Mapping[str, object]],
    dict[str, Mapping[str, object]],
    dict[str, Mapping[str, object]],
]:
    warehouses = _unique_by_id(
        _records(prepared, "warehouses"),
        "id",
        "Active warehouse",
    )
    for warehouse_id, warehouse in warehouses.items():
        if warehouse.get("is_active") is not True:
            raise ValueError(f"Warehouse {warehouse_id} is not active.")
        if not _valid_depot(warehouse):
            raise ValueError(
                f"Active warehouse {warehouse_id} has invalid depot coordinates."
            )
    pending_orders = _unique_by_id(
        _records(prepared, "pending_orders"),
        "order_id",
        "Pending order",
    )
    jobs = _unique_by_id(
        _records(prepared, "jobs"),
        "order_id",
        "Prepared order",
    )
    rejected = _unique_by_id(
        _records(prepared, "rejected_orders"),
        "order_id",
        "Rejected order",
    )

    for order_id, order in pending_orders.items():
        warehouse_id = _record_id(order, "warehouse_id", f"Pending order {order_id}")
        if warehouse_id not in warehouses:
            raise ValueError(
                f"Pending order {order_id} belongs to an inactive or unknown warehouse."
            )
    for order_id, job in jobs.items():
        if order_id not in pending_orders:
            raise ValueError(f"Prepared order {order_id} is not in pending orders.")
        if (
            str(job.get("warehouse_id"))
            != str(pending_orders[order_id]["warehouse_id"])
        ):
            raise ValueError(
                f"Prepared order {order_id} has conflicting warehouse data."
            )
    for order_id, order in rejected.items():
        if order_id not in pending_orders:
            raise ValueError(f"Rejected order {order_id} is not in pending orders.")
        reason = order.get("reason")
        if reason is None or not str(reason).strip():
            raise ValueError(f"Rejected order {order_id} has no rejection reason.")

    if set(jobs).intersection(rejected):
        raise ValueError("An order cannot be both prepared and rejected.")
    if set(jobs).union(rejected) != set(pending_orders):
        missing = sorted(set(pending_orders) - set(jobs) - set(rejected))
        extra = sorted((set(jobs) | set(rejected)) - set(pending_orders))
        raise ValueError(
            "Global preparation order accounting mismatch "
            f"(missing={missing}, extra={extra})."
        )

    for order_id, job in jobs.items():
        _order_load(job)

    return warehouses, pending_orders, jobs, rejected


def _check_output_accounting(
    pending_order_ids: set[str],
    trips: Sequence[Mapping[str, object]],
    unassigned_orders: Sequence[Mapping[str, object]],
) -> None:
    accounted_ids = []
    for trip in trips:
        order_ids = trip["order_ids"]
        if len(order_ids) != len(set(order_ids)):
            raise RuntimeError(f"Trip {trip['trip_id']} contains duplicate orders.")
        accounted_ids.extend(order_ids)
    accounted_ids.extend(order["order_id"] for order in unassigned_orders)

    if len(accounted_ids) != len(set(accounted_ids)):
        raise RuntimeError("The global plan contains duplicate order assignments.")
    if set(accounted_ids) != pending_order_ids:
        missing = sorted(pending_order_ids - set(accounted_ids))
        extra = sorted(set(accounted_ids) - pending_order_ids)
        raise RuntimeError(
            "The global plan does not account for every pending order exactly once "
            f"(missing={missing}, extra={extra})."
        )


def plan_global_trips(prepared: Mapping[str, object]) -> dict:
    """Pack global prepared jobs into deterministic, capacity-safe vehicle trips."""
    warehouses, pending_orders, jobs, rejected = _validate_input_accounting(prepared)
    eligible_drivers = _records(prepared, "eligible_drivers")
    vehicles_by_id = _vehicle_driver_map(
        _records(prepared, "vehicles"),
        eligible_drivers,
        warehouses,
    )
    vehicles = [vehicles_by_id[key] for key in sorted(vehicles_by_id)]

    unassigned_by_id = {}
    for order_id, rejected_order in rejected.items():
        unassigned_by_id[order_id] = {
            **pending_orders[order_id],
            "reason": str(rejected_order["reason"]),
            "status": "rejected",
        }

    candidates_by_order = {}
    pressure_by_order = {}
    for order_id, job in jobs.items():
        weight, volume = _order_load(job)
        candidates = [
            vehicle for vehicle in vehicles
            if weight <= vehicle["capacity_weight_grams"]
            and volume <= vehicle["capacity_volume_cm3"]
        ]
        if not candidates:
            unassigned_by_id[order_id] = {
                **pending_orders[order_id],
                "reason": (
                    "No eligible vehicles are available."
                    if not vehicles
                    else "Order exceeds every eligible vehicle's weight or volume capacity."
                ),
                "status": "unassigned",
            }
            continue
        candidates_by_order[order_id] = candidates
        pressure_by_order[order_id] = _capacity_pressure(
            weight,
            volume,
            candidates,
        )

    ordered_jobs = sorted(
        (
            (order_id, job)
            for order_id, job in jobs.items()
            if order_id in candidates_by_order
        ),
        key=lambda item: (
            len(candidates_by_order[item[0]]),
            -pressure_by_order[item[0]],
            -item[1]["weight_grams"],
            -item[1]["volume_cm3"],
            str(item[1]["warehouse_id"]),
            item[0],
        ),
    )

    trips = []
    trip_count_by_vehicle = {vehicle["vehicle_id"]: 0 for vehicle in vehicles}
    for order_id, job in ordered_jobs:
        weight, volume = _order_load(job)
        warehouse_id = str(job["warehouse_id"])
        fitting_trips = []

        for trip in trips:
            vehicle = vehicles_by_id[trip["vehicle_id"]]
            if len(trip["order_ids"]) >= MAX_ORDERS_PER_TRIP:
                continue
            next_weight = trip["total_weight_grams"] + weight
            next_volume = trip["total_volume_cm3"] + volume
            if (
                next_weight > vehicle["capacity_weight_grams"]
                or next_volume > vehicle["capacity_volume_cm3"]
            ):
                continue
            weight_utilization = (
                next_weight / vehicle["capacity_weight_grams"]
            )
            volume_utilization = (
                next_volume / vehicle["capacity_volume_cm3"]
            )
            fitting_trips.append((
                (
                    0 if warehouse_id not in trip["_warehouse_ids"] else 1,
                    (1 - weight_utilization) + (1 - volume_utilization),
                    abs(weight_utilization - volume_utilization),
                    trip_count_by_vehicle[trip["vehicle_id"]],
                    trip["trip_sequence"],
                    trip["vehicle_id"],
                ),
                trip,
            ))

        if fitting_trips:
            _, selected_trip = min(fitting_trips, key=lambda item: item[0])
        else:
            candidate_vehicles = candidates_by_order[order_id]

            def new_trip_score(vehicle):
                weight_utilization = weight / vehicle["capacity_weight_grams"]
                volume_utilization = volume / vehicle["capacity_volume_cm3"]
                return (
                    trip_count_by_vehicle[vehicle["vehicle_id"]],
                    (1 - weight_utilization) + (1 - volume_utilization),
                    abs(weight_utilization - volume_utilization),
                    vehicle["vehicle_id"],
                )

            vehicle = min(candidate_vehicles, key=new_trip_score)
            sequence = trip_count_by_vehicle[vehicle["vehicle_id"]] + 1
            trip_count_by_vehicle[vehicle["vehicle_id"]] = sequence
            location = dict(vehicle["home_warehouse_location"])
            selected_trip = {
                "trip_id": f"{vehicle['vehicle_id']}:trip:{sequence}",
                "vehicle_id": vehicle["vehicle_id"],
                "driver_id": vehicle["driver_id"],
                "home_warehouse_id": vehicle["home_warehouse_id"],
                "home_warehouse_location": location,
                "start": {
                    "warehouse_id": vehicle["home_warehouse_id"],
                    "location": dict(location),
                },
                "end": {
                    "warehouse_id": vehicle["home_warehouse_id"],
                    "location": dict(location),
                },
                "trip_sequence": sequence,
                "order_ids": [],
                "order_warehouse_ids": [],
                "total_weight_grams": 0,
                "total_volume_cm3": 0,
                "capacity_weight_grams": vehicle["capacity_weight_grams"],
                "capacity_volume_cm3": vehicle["capacity_volume_cm3"],
                "_warehouse_ids": set(),
            }
            trips.append(selected_trip)

        selected_trip["order_ids"].append(order_id)
        selected_trip["total_weight_grams"] += weight
        selected_trip["total_volume_cm3"] += volume
        selected_trip["_warehouse_ids"].add(warehouse_id)
        if warehouse_id not in selected_trip["order_warehouse_ids"]:
            selected_trip["order_warehouse_ids"].append(warehouse_id)

    planned_order_ids = {
        order_id for trip in trips for order_id in trip["order_ids"]
    }
    for job in jobs.values():
        order_id = str(job["order_id"])
        if order_id not in unassigned_by_id and order_id not in planned_order_ids:
            unassigned_by_id[order_id] = {
                **pending_orders[order_id],
                "reason": "No eligible vehicle could be selected for this order.",
                "status": "unassigned",
            }

    public_trips = []
    for trip in sorted(
        trips,
        key=lambda item: (item["vehicle_id"], item["trip_sequence"]),
    ):
        vehicle = vehicles_by_id[trip["vehicle_id"]]
        public_trip = {
            key: value for key, value in trip.items()
            if not key.startswith("_")
        }
        public_trip["weight_utilization_percent"] = round(
            trip["total_weight_grams"]
            / vehicle["capacity_weight_grams"]
            * 100,
            2,
        )
        public_trip["volume_utilization_percent"] = round(
            trip["total_volume_cm3"]
            / vehicle["capacity_volume_cm3"]
            * 100,
            2,
        )
        public_trips.append(public_trip)

    unassigned_orders = [
        unassigned_by_id[order_id]
        for order_id in pending_orders
        if order_id in unassigned_by_id
    ]
    _check_output_accounting(
        set(pending_orders),
        public_trips,
        unassigned_orders,
    )

    return {
        "status": "partial" if unassigned_orders else "ready",
        "warehouses": list(warehouses.values()),
        "trips": public_trips,
        "unassigned_orders": unassigned_orders,
        "counts": {
            "pending_orders": len(pending_orders),
            "prepared_orders": len(jobs),
            "assigned_orders": sum(len(trip["order_ids"]) for trip in public_trips),
            "unassigned_orders": len(unassigned_orders),
            "rejected_orders": len(rejected),
            "trips": len(public_trips),
            "vehicles_used": len({trip["vehicle_id"] for trip in public_trips}),
        },
    }
