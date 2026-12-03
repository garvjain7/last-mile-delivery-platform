from dataclasses import dataclass
from fractions import Fraction
from typing import Mapping, Sequence
from uuid import UUID

from sqlalchemy import text

from app.core.database import AsyncSessionLocal
from app.services.routing_preparation import prepare_routing_inputs


@dataclass(frozen=True)
class BatchDefinition:
    batch_number: int
    offset: int
    max_orders: int


@dataclass(frozen=True)
class _Vehicle:
    vehicle_id: str
    driver_id: str
    capacity_weight_grams: int
    capacity_volume_cm3: int


@dataclass
class _ResidualEdge:
    target: int
    reverse_index: int
    capacity: int
    cost: tuple[Fraction | int, ...]


def _validate_batches(
    batches: Sequence[BatchDefinition],
) -> list[BatchDefinition]:
    if any(
        type(value) is not int
        for batch in batches
        for value in (batch.batch_number, batch.offset, batch.max_orders)
    ):
        raise ValueError("Batch numbers, offsets, and limits must be integers.")

    ordered = sorted(batches, key=lambda batch: batch.batch_number)
    expected_offset = 0

    for expected_number, batch in enumerate(ordered, start=1):
        if batch.batch_number != expected_number:
            raise ValueError("Batch numbers must be consecutive, starting at 1.")
        if batch.offset != expected_offset:
            raise ValueError("Batch offsets must be consecutive, starting at 0.")
        if not 1 <= batch.max_orders <= 30:
            raise ValueError("Each batch max_orders must be between 1 and 30.")
        expected_offset += batch.max_orders

    return ordered


def _deduplicate_vehicles(
    rows: Sequence[Mapping[str, object]],
) -> dict[str, _Vehicle]:
    vehicles: dict[str, _Vehicle] = {}
    ordered_rows = sorted(
        rows,
        key=lambda row: (str(row["vehicle_id"]), str(row["driver_id"])),
    )

    for row in ordered_rows:
        vehicle_id = str(row["vehicle_id"])
        candidate = _Vehicle(
            vehicle_id=vehicle_id,
            driver_id=str(row["driver_id"]),
            capacity_weight_grams=int(row["capacity_weight_grams"]),
            capacity_volume_cm3=int(row["capacity_volume_cm3"]),
        )
        if candidate.capacity_weight_grams <= 0 or candidate.capacity_volume_cm3 <= 0:
            raise ValueError("Prepared vehicle capacities must be positive.")

        existing = vehicles.get(vehicle_id)
        if existing is None:
            vehicles[vehicle_id] = candidate
        elif (
            existing.capacity_weight_grams != candidate.capacity_weight_grams
            or existing.capacity_volume_cm3 != candidate.capacity_volume_cm3
        ):
            raise ValueError(
                f"Conflicting capacities returned for physical vehicle {vehicle_id}."
            )

    return vehicles


def _add_edge(
    graph: list[list[_ResidualEdge]],
    source: int,
    target: int,
    capacity: int,
    cost: tuple[Fraction | int, ...],
) -> _ResidualEdge:
    forward = _ResidualEdge(target, len(graph[target]), capacity, cost)
    reverse = _ResidualEdge(
        source,
        len(graph[source]),
        0,
        tuple(-part for part in cost),
    )
    graph[source].append(forward)
    graph[target].append(reverse)
    return forward


def _minimum_cost_maximum_matching(
    feasible_vehicles: Sequence[Mapping[str, _Vehicle]],
    batch_totals: Sequence[tuple[int, int]],
) -> dict[int, str]:
    """Maximize assignment count, then minimize capacity waste and imbalance."""
    batch_count = len(feasible_vehicles)
    vehicle_ids = sorted({
        vehicle_id
        for batch_vehicles in feasible_vehicles
        for vehicle_id in batch_vehicles
    })
    if not batch_count or not vehicle_ids:
        return {}

    vehicle_rank = {vehicle_id: rank for rank, vehicle_id in enumerate(vehicle_ids)}
    source = 0
    batch_start = 1
    vehicle_start = batch_start + batch_count
    sink = vehicle_start + len(vehicle_ids)
    graph: list[list[_ResidualEdge]] = [[] for _ in range(sink + 1)]
    zero_cost: tuple[Fraction | int, ...] = (
        Fraction(0),
        Fraction(0),
        *(0 for _ in range(2 * batch_count)),
    )
    match_edges: dict[tuple[int, str], _ResidualEdge] = {}

    for batch_index, batch_vehicles in enumerate(feasible_vehicles):
        batch_node = batch_start + batch_index
        _add_edge(graph, source, batch_node, 1, zero_cost)

        for vehicle_id in sorted(batch_vehicles):
            vehicle = batch_vehicles[vehicle_id]
            weight_utilization = (
                Fraction(0)
                if vehicle.capacity_weight_grams == 0
                else Fraction(
                    batch_totals[batch_index][0],
                    vehicle.capacity_weight_grams,
                )
            )
            volume_utilization = (
                Fraction(0)
                if vehicle.capacity_volume_cm3 == 0
                else Fraction(
                    batch_totals[batch_index][1],
                    vehicle.capacity_volume_cm3,
                )
            )
            unused_capacity = (
                (Fraction(1) - weight_utilization
                 if vehicle.capacity_weight_grams > 0 else Fraction(0))
                + (Fraction(1) - volume_utilization
                   if vehicle.capacity_volume_cm3 > 0 else Fraction(0))
            )
            imbalance = abs(weight_utilization - volume_utilization)
            tie_breakers = [0] * (2 * batch_count)
            tie_breakers[batch_index] = -1
            tie_breakers[batch_count + batch_index] = vehicle_rank[vehicle_id]
            cost = (unused_capacity, imbalance, *tie_breakers)
            match_edges[(batch_index, vehicle_id)] = _add_edge(
                graph,
                batch_node,
                vehicle_start + vehicle_rank[vehicle_id],
                1,
                cost,
            )

    for rank in range(len(vehicle_ids)):
        _add_edge(graph, vehicle_start + rank, sink, 1, zero_cost)

    while True:
        distances: list[tuple[Fraction | int, ...] | None] = [
            None for _ in graph
        ]
        previous: list[tuple[int, int] | None] = [None for _ in graph]
        distances[source] = zero_cost

        for _ in range(len(graph) - 1):
            changed = False
            for node, edges in enumerate(graph):
                current_cost = distances[node]
                if current_cost is None:
                    continue
                for edge_index, edge in enumerate(edges):
                    if edge.capacity <= 0:
                        continue
                    candidate_cost = tuple(
                        left + right
                        for left, right in zip(current_cost, edge.cost)
                    )
                    known_cost = distances[edge.target]
                    if known_cost is None or candidate_cost < known_cost:
                        distances[edge.target] = candidate_cost
                        previous[edge.target] = (node, edge_index)
                        changed = True
            if not changed:
                break

        if previous[sink] is None:
            break

        node = sink
        while node != source:
            predecessor = previous[node]
            if predecessor is None:
                raise RuntimeError("Could not reconstruct a vehicle assignment.")
            previous_node, edge_index = predecessor
            edge = graph[previous_node][edge_index]
            edge.capacity -= 1
            graph[node][edge.reverse_index].capacity += 1
            node = previous_node

    assignments = {}
    for (batch_index, vehicle_id), edge in match_edges.items():
        if edge.capacity == 0:
            assignments[batch_index] = vehicle_id
    return assignments


async def plan_batch_assignments(
    warehouse_id: UUID,
    batches: Sequence[BatchDefinition],
    *,
    include_prepared_data: bool = False,
) -> list[dict]:
    """Plan read-only, one-vehicle-per-batch assignments for a whole preview run."""
    ordered_batches = _validate_batches(batches)
    if not ordered_batches:
        return []

    prepared_batches = []
    eligible_vehicles_by_batch: list[dict[str, _Vehicle]] = []
    batch_totals: list[tuple[int, int] | None] = []
    reasons: list[str | None] = []
    prepared_inputs_by_batch: list[dict] = []
    raw_prepared_batches = []

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(
                text(
                    "SET TRANSACTION "
                    "ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
            )

            for batch in ordered_batches:
                prepared = await prepare_routing_inputs(
                    warehouse_id=warehouse_id,
                    max_orders=batch.max_orders,
                    offset=batch.offset,
                    session=session,
                )
                raw_prepared_batches.append((batch, prepared))

    for batch, prepared in raw_prepared_batches:
        jobs = prepared.get("jobs", [])
        rejected_orders = prepared.get("orders_rejected", [])
        if not isinstance(jobs, list) or not isinstance(rejected_orders, list):
            raise ValueError("Routing preparation returned malformed order data.")

        vehicles = _deduplicate_vehicles(prepared.get("vehicles", []))
        prepared_count = len(jobs)
        rejected_count = len(rejected_orders)
        considered_count = int(prepared.get("orders_considered", 0))
        reason = None

        if prepared.get("status") == "warehouse_inactive":
            reason = prepared.get("message") or "Warehouse is inactive."
        elif prepared.get("status") == "warehouse_not_found_or_inactive":
            reason = "The warehouse was not found or is inactive."
        elif rejected_count:
            reason = (
                f"{rejected_count} pending order(s) were rejected during preparation; "
                "partial batch assignment is not allowed."
            )
        elif considered_count != batch.max_orders:
            reason = (
                f"Only {considered_count} of {batch.max_orders} requested pending "
                "orders were returned."
            )
        elif prepared_count + rejected_count != considered_count:
            reason = (
                "Preparation did not account for every pending order in the batch."
            )
        elif prepared_count != batch.max_orders:
            reason = (
                f"Only {prepared_count} of {batch.max_orders} requested pending "
                "orders were prepared."
            )

        totals = None
        if reason is None:
            total_weight = 0
            total_volume = 0
            for job in jobs:
                weight = job["weight_grams"]
                volume = job["volume_cm3"]
                if (
                    type(weight) is not int
                    or type(volume) is not int
                    or weight < 0
                    or volume < 0
                ):
                    raise ValueError(
                        "Prepared order loads must be non-negative integer units."
                    )
                total_weight += weight
                total_volume += volume
            totals = (total_weight, total_volume)

        prepared_batches.append({
            "definition": batch,
            "prepared_count": prepared_count,
            "rejected_count": rejected_count,
        })
        eligible_vehicles_by_batch.append(vehicles)
        batch_totals.append(totals)
        reasons.append(reason)
        prepared_inputs_by_batch.append(prepared)

    matching_totals = [
        totals if totals is not None else (0, 0)
        for totals in batch_totals
    ]
    feasible_vehicles: list[dict[str, _Vehicle]] = []
    for index, vehicles in enumerate(eligible_vehicles_by_batch):
        totals = batch_totals[index]
        feasible = {}
        if totals is not None:
            weight, volume = totals
            feasible = {
                vehicle_id: vehicle
                for vehicle_id, vehicle in vehicles.items()
                if weight <= vehicle.capacity_weight_grams
                and volume <= vehicle.capacity_volume_cm3
            }
        feasible_vehicles.append(feasible)

    assignments = _minimum_cost_maximum_matching(
        feasible_vehicles,
        matching_totals,
    )
    results = []

    for index, batch in enumerate(prepared_batches):
        definition = batch["definition"]
        selected_vehicle = None
        selected_vehicle_id = assignments.get(index)
        if selected_vehicle_id is not None:
            selected_vehicle = eligible_vehicles_by_batch[index][selected_vehicle_id]

        reason = reasons[index]
        if reason is None and selected_vehicle is None:
            if not eligible_vehicles_by_batch[index]:
                reason = "No eligible driver and vehicle are available for this batch."
            elif not feasible_vehicles[index]:
                reason = (
                    "No eligible vehicle can carry the complete batch within "
                    "both weight and volume capacities."
                )
            else:
                reason = (
                    "All capacity-feasible vehicles are assigned to other batches "
                    "in this preview run."
                )

        totals = batch_totals[index]
        assigned = selected_vehicle is not None
        weight = totals[0] if totals is not None else None
        volume = totals[1] if totals is not None else None
        weight_capacity = (
            selected_vehicle.capacity_weight_grams if assigned else None
        )
        volume_capacity = (
            selected_vehicle.capacity_volume_cm3 if assigned else None
        )
        result = {
            "batch_number": definition.batch_number,
            "batch_index": definition.batch_number - 1,
            "offset": definition.offset,
            "requested_order_count": definition.max_orders,
            "prepared_order_count": batch["prepared_count"],
            "rejected_order_count": batch["rejected_count"],
            "status": "assigned" if assigned else "unassignable",
            "selected_vehicle_id": selected_vehicle_id,
            "selected_driver_id": (
                selected_vehicle.driver_id if assigned else None
            ),
            "batch_total_weight_grams": weight,
            "batch_total_volume_cm3": volume,
            "vehicle_weight_capacity_grams": weight_capacity,
            "vehicle_volume_capacity_cm3": volume_capacity,
            "weight_utilization_percent": (
                round(weight / weight_capacity * 100, 2)
                if assigned and weight_capacity else 0.0 if assigned else None
            ),
            "volume_utilization_percent": (
                round(volume / volume_capacity * 100, 2)
                if assigned and volume_capacity else 0.0 if assigned else None
            ),
            "reason": None if assigned else reason,
        }
        if include_prepared_data:
            result["_prepared_inputs"] = dict(prepared_inputs_by_batch[index])
            result["_prepared_inputs"]["vehicles"] = (
                [{
                    "vehicle_id": selected_vehicle.vehicle_id,
                    "driver_id": selected_vehicle.driver_id,
                    "capacity_weight_grams": (
                        selected_vehicle.capacity_weight_grams
                    ),
                    "capacity_volume_cm3": (
                        selected_vehicle.capacity_volume_cm3
                    ),
                }]
                if assigned else []
            )
            result["_prepared_inputs"]["vehicles_prepared"] = (
                len(eligible_vehicles_by_batch[index])
            )
        results.append(result)

    return results
