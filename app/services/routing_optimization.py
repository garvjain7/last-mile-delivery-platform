
import logging
from collections import Counter
from time import perf_counter
from uuid import UUID

from websockets import route

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from app.services.osrm_client import osrm_client
from app.services.routing_preparation import prepare_routing_inputs
from app.services.two_opt import (
    calculate_route_distance,
    two_opt,
)
from app.services.vroom_client import run_vroom

logger = logging.getLogger(__name__)


def _validate_ortools_batch_routes(
    routes: list[dict],
    jobs: list[dict],
    vehicles: list[dict],
) -> None:
    if len(vehicles) != 1:
        raise RuntimeError("Batch optimization requires exactly one vehicle.")

    vehicle = vehicles[0]
    expected_order_ids = [str(job["order_id"]) for job in jobs]
    if len(set(expected_order_ids)) != len(expected_order_ids):
        raise RuntimeError("Prepared batch contains duplicate order IDs.")

    actual_order_ids = []
    for vehicle_route in routes:
        if str(vehicle_route["vehicle_id"]) != str(vehicle["vehicle_id"]):
            raise RuntimeError("OR-Tools returned a route for an unselected vehicle.")
        if str(vehicle_route["driver_id"]) != str(vehicle["driver_id"]):
            raise RuntimeError("OR-Tools returned a route for an unselected driver.")
        route_nodes = vehicle_route["route"]
        if len(route_nodes) < 2 or route_nodes[0] != 0 or route_nodes[-1] != 0:
            raise RuntimeError("OR-Tools route does not return to its depot.")

        assigned_weight = 0
        assigned_volume = 0
        for node in route_nodes:
            if node == 0:
                continue
            if not 1 <= node <= len(jobs):
                raise RuntimeError("OR-Tools returned an invalid order node.")
            job = jobs[node - 1]
            actual_order_ids.append(str(job["order_id"]))
            assigned_weight += job["weight_grams"]
            assigned_volume += job["volume_cm3"]

        if (
            assigned_weight > vehicle["capacity_weight_grams"]
            or assigned_volume > vehicle["capacity_volume_cm3"]
        ):
            raise RuntimeError("OR-Tools route exceeds vehicle capacity.")

    if Counter(actual_order_ids) != Counter(expected_order_ids):
        raise RuntimeError(
            "OR-Tools did not assign every batch order exactly once."
        )


def _validate_vroom_batch_routes(
    result: dict,
    jobs: list[dict],
    job_id_map: dict[int, dict],
    vehicle_id_map: dict[int, dict],
    vehicles: list[dict],
) -> None:
    if len(vehicles) != 1:
        raise RuntimeError("Batch optimization requires exactly one vehicle.")

    expected_order_ids = [str(job["order_id"]) for job in jobs]
    if len(set(expected_order_ids)) != len(expected_order_ids):
        raise RuntimeError("Prepared batch contains duplicate order IDs.")

    actual_order_ids = []
    for route in result.get("routes", []):
        vehicle = vehicle_id_map.get(route.get("vehicle"))
        if vehicle is None or str(vehicle["vehicle_id"]) != str(
            vehicles[0]["vehicle_id"]
        ):
            raise RuntimeError("VROOM returned a route for an unselected vehicle.")

        assigned_weight = 0
        assigned_volume = 0
        for step in route.get("steps", []):
            if step.get("type") != "job":
                continue
            job = job_id_map.get(step.get("id"))
            if job is None:
                raise RuntimeError("VROOM returned an unknown order.")
            actual_order_ids.append(str(job["order_id"]))
            assigned_weight += job["weight_grams"]
            assigned_volume += job["volume_cm3"]

        if (
            assigned_weight > vehicle["capacity_weight_grams"]
            or assigned_volume > vehicle["capacity_volume_cm3"]
        ):
            raise RuntimeError("VROOM route exceeds vehicle capacity.")

    if result.get("unassigned"):
        raise RuntimeError("VROOM left one or more batch orders unassigned.")
    if Counter(actual_order_ids) != Counter(expected_order_ids):
        raise RuntimeError("VROOM did not assign every batch order exactly once.")


def calculate_route_duration(
    route: list[int],
    duration_matrix: list[list[float]],
) -> float:
    """Calculate estimated route duration in seconds."""
    return sum(
        duration_matrix[route[i]][route[i + 1]]
        for i in range(len(route) - 1)
    )


def calculate_improvement(
    baseline: float,
    optimized: float,
) -> tuple[float, float]:
    """
    Return (amount saved, improvement percentage).

    A negative saving means the route is worse than the baseline.
    """
    saved = baseline - optimized

    percentage = (
        (saved / baseline) * 100
        if baseline > 0
        else 0.0
    )

    return saved, percentage


def describe_route(
    route: list[int],
    jobs: list[dict],
) -> list[dict]:
    """Convert numerical route indexes into readable stops."""
    result = []

    for index in route:
        if index == 0:
            result.append({"type": "warehouse"})
        else:
            result.append({
                "type": "order",
                "order_id": jobs[index - 1]["order_id"],
            })

    return result


def describe_optimized_route(
    route: list[int],
    jobs: list[dict],
    warehouse: dict,
) -> list[dict]:
    """Attach coordinates to the solver's existing stop sequence."""
    result = []

    for index in route:
        if index == 0:
            result.append({
                "type": "warehouse",
                "order_id": None,
                "latitude": warehouse["latitude"],
                "longitude": warehouse["longitude"],
            })
        else:
            job = jobs[index - 1]
            longitude, latitude = job["location"]
            result.append({
                "type": "order",
                "order_id": job["order_id"],
                "latitude": latitude,
                "longitude": longitude,
            })

    return result


def build_vroom_input(
    prepared: dict,
    jobs: list[dict],
    vehicles: list[dict],
) -> tuple[dict, dict, dict]:

    warehouse = prepared["warehouse_location"]

    warehouse_location = [
        warehouse["longitude"],
        warehouse["latitude"],
    ]

    vroom_vehicles = []
    vroom_jobs = []

    job_id_map = {}
    vehicle_id_map = {}

    for index, vehicle in enumerate(vehicles, start=1):
        vehicle_id_map[index] = vehicle

        vroom_vehicles.append({
            "id": index,
            "start": warehouse_location,
            "end": warehouse_location,
            "capacity": [
                vehicle["capacity_weight_grams"],
                vehicle["capacity_volume_cm3"],
            ],
        })

    for index, job in enumerate(jobs, start=1):
        job_id_map[index] = job

        vroom_jobs.append({
            "id": index,
            "location": job["location"],
            "delivery": [
                job["weight_grams"],
                job["volume_cm3"],
            ],
        })

    return {
        "vehicles": vroom_vehicles,
        "jobs": vroom_jobs,
    }, job_id_map, vehicle_id_map

def solve_with_ortools_gls(
    distance_matrix: list[list[float]],
    jobs: list[dict],
    vehicles: list[dict],
    time_limit_seconds: int = 5,
    duration_matrix: list[list[float]] | None = None,
    duration_span_coefficient: int = 1,
    max_route_duration_seconds: int | None = None,
) -> tuple[list[dict], float]:

    started_at = perf_counter()

    number_of_locations = len(distance_matrix)
    number_of_vehicles = len(vehicles)

    if number_of_vehicles == 0:
        raise ValueError("No eligible vehicles available.")

    # Each vehicle starts and ends at warehouse node 0.
    manager = pywrapcp.RoutingIndexManager(
        number_of_locations,
        number_of_vehicles,
        0,
    )

    routing = pywrapcp.RoutingModel(manager)

    # 1. Distance objective
    def distance_callback(from_index, to_index):
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)

        return int(round(
            distance_matrix[from_node][to_node]
        ))

    distance_callback_index = routing.RegisterTransitCallback(
        distance_callback
    )

    routing.SetArcCostEvaluatorOfAllVehicles(
        distance_callback_index
    )

    # 2. Weight capacity constraint
    weight_demands = [0] + [
        job["weight_grams"] for job in jobs
    ]

    def weight_callback(from_index):
        node = manager.IndexToNode(from_index)
        return weight_demands[node]

    weight_callback_index = routing.RegisterUnaryTransitCallback(
        weight_callback
    )

    weight_capacities = []
    for i, vehicle in enumerate(vehicles, start=1):
        weight_capacities.append(vehicle["capacity_weight_grams"])
        print(f"\nVehicle {i}")
        print("Vehicle ID:", vehicle["vehicle_id"])
        print("Weight capacity:", vehicle["capacity_weight_grams"], "grams")
        print("Volume capacity:", vehicle["capacity_volume_cm3"], "cm3")
    
    

    routing.AddDimensionWithVehicleCapacity(
        weight_callback_index,
        0,
        weight_capacities,
        True,
        "Weight",
    )

    
    # 3. Volume capacity constraint
    volume_demands = [0] + [
        job["volume_cm3"] for job in jobs
    ]

    def volume_callback(from_index):
        node = manager.IndexToNode(from_index)
        return volume_demands[node]

    volume_callback_index = routing.RegisterUnaryTransitCallback(
        volume_callback
    )

    volume_capacities = [
        vehicle["capacity_volume_cm3"]
        for vehicle in vehicles
    ]

    routing.AddDimensionWithVehicleCapacity(
        volume_callback_index,
        0,
        volume_capacities,
        True,
        "Volume",
    )

    # 4. Driving-time dimension (used by the hybrid solver)
    if duration_matrix is not None:

        def duration_callback(from_index, to_index):
            from_node = manager.IndexToNode(from_index)
            to_node = manager.IndexToNode(to_index)

            return int(round(
                duration_matrix[from_node][to_node]
            ))

        duration_callback_index = routing.RegisterTransitCallback(
            duration_callback
        )

        # Maximum allowed route duration: 24 hours.
        
        # Set the maximum allowed duration for each vehicle route.
        route_duration_limit = (
            max_route_duration_seconds
            if max_route_duration_seconds is not None
            else 24 * 60 * 60
        )

        if route_duration_limit <= 0:
            raise ValueError("Maximum route duration must be positive.")

        routing.AddDimension(
            duration_callback_index,
            0,
            route_duration_limit,
            True,
            "Time",
        )

        time_dimension = routing.GetDimensionOrDie("Time")

        # Penalize solutions with a very long individual vehicle route.
        time_dimension.SetGlobalSpanCostCoefficient(
            duration_span_coefficient
        )

    # 5. Search strategy
    search_parameters = pywrapcp.DefaultRoutingSearchParameters()

    search_parameters.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    )

    search_parameters.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )

    search_parameters.time_limit.seconds = time_limit_seconds

    solution = routing.SolveWithParameters(search_parameters)

    runtime_seconds = perf_counter() - started_at

    if solution is None:
        raise RuntimeError(
            "No feasible multi-vehicle solution found. "
            "Check total vehicle capacities and order loads."
        )

    # 5. Extract individual vehicle routes
    routes = []
    visited_nodes = set()

    for vehicle_index, vehicle in enumerate(vehicles):

        route = []
        index = routing.Start(vehicle_index)

        while not routing.IsEnd(index):
            node = manager.IndexToNode(index)
            route.append(node)

            if node != 0:
                visited_nodes.add(node)

            index = solution.Value(routing.NextVar(index))

        route.append(manager.IndexToNode(index))

        # Ignore vehicles that were not assigned any orders.
        if len(route) <= 2:
            continue

        routes.append({
            "vehicle_id": vehicle["vehicle_id"],
            "driver_id": vehicle["driver_id"],
            "route": route,
        })

    # Every order must be assigned exactly once.
    expected_nodes = set(range(1, number_of_locations))

    if visited_nodes != expected_nodes:
        raise RuntimeError(
            "Not all orders were assigned exactly once."
        )

    return routes, runtime_seconds

def solve_with_ortools_gls_hybrid(
    distance_matrix: list[list[float]],
    duration_matrix: list[list[float]],
    jobs: list[dict],
    vehicles: list[dict],
    time_limit_seconds: int = 5,
    duration_span_coefficient: int = 1,
) -> tuple[list[dict], float]:
    """
    Hybrid optimization:
    - Minimizes total road distance.
    - Penalizes excessively long vehicle routes.
    - Respects weight and volume capacities.
    """

    return solve_with_ortools_gls(
        distance_matrix=distance_matrix,
        duration_matrix=duration_matrix,
        jobs=jobs,
        vehicles=vehicles,
        time_limit_seconds=time_limit_seconds,
        duration_span_coefficient=duration_span_coefficient,
    )



async def preview_route_optimization(
    warehouse_id: UUID,
    max_orders: int = 10,
    offset: int = 0,
    *,
    prepared_inputs: dict | None = None,
    vehicles_override: list[dict] | None = None,
    capture_algorithm_errors: bool = False,
    include_vroom_depot_coordinates: bool = False,
) -> dict:
    """
    Compare a baseline route, 2-opt, and OR-Tools + GLS.

    This is a single-vehicle preview. It does not assign drivers,
    create production routes, or modify database records.
    """
    if not 1 <= max_orders <= 30:
        raise ValueError(
            "max_orders must be between 1 and 30."
        )
    if offset < 0:
        raise ValueError("offset must be non-negative.")

    if prepared_inputs is None:
        prepared = await prepare_routing_inputs(
            warehouse_id=warehouse_id,
            max_orders=max_orders,
            offset=offset,
        )
    else:
        prepared = dict(prepared_inputs)

    if vehicles_override is not None:
        if len(vehicles_override) != 1:
            raise ValueError(
                "A batch optimization must receive exactly one selected vehicle."
            )
        prepared["vehicles"] = list(vehicles_override)
        prepared["vehicles_prepared"] = 1

    if prepared["status"] in (
        "warehouse_not_found_or_inactive",
        "warehouse_inactive",
    ):
        return {
            "status": prepared["status"],
            "warehouse_id": str(warehouse_id),
            "warehouse_location": None,
            "orders_considered": 0,
            "jobs_prepared": 0,
            "orders_rejected": [],
            "vehicles_prepared": 0,
            "message": prepared.get(
                "message",
                "Warehouse not found or inactive.",
            ),
        }
    vehicles = prepared["vehicles"]
    jobs = prepared["jobs"]

    if not jobs:
        return {
            "status": "no_valid_orders",
            "warehouse_id": str(warehouse_id),
            "warehouse_location": prepared.get("warehouse_location"),
            "orders_considered": prepared.get(
                "orders_considered", 0
            ),
            "jobs_prepared": 0,
            "orders_rejected": prepared.get(
                "orders_rejected", []
            ),
            "vehicles_prepared": prepared.get(
                "vehicles_prepared", 0
            ),
            "message": (
                "No valid orders are available for optimization."
            ),
        }

    total_weight = sum(job["weight_grams"] for job in jobs)
    total_volume = sum(job["volume_cm3"] for job in jobs)
    print("\n========== ORDER LOAD DETAILS ==========")

    for i, job in enumerate(jobs, start=1):
        print(
            f"Order {i}: "
            f"Weight = {job['weight_grams']} grams, "
            f"Volume = {job['volume_cm3']} cm3"
        )

    print("========================================")

    total_weight_capacity = sum(
        vehicle["capacity_weight_grams"] for vehicle in vehicles
    )

    total_volume_capacity = sum(
        vehicle["capacity_volume_cm3"] for vehicle in vehicles
    )

    print("\n========== 30 ORDER DEBUG ==========")

    print("Total orders:", len(jobs))
    print("Available vehicles:", len(vehicles))

    print("Total weight:", total_weight)
    print("Total weight capacity:", total_weight_capacity)

    print("Total volume:", total_volume)
    print("Total volume capacity:", total_volume_capacity)

    for vehicle in vehicles:
        print("\nVehicle:", vehicle["vehicle_id"])
        print("Weight capacity:", vehicle["capacity_weight_grams"])
        print("Volume capacity:", vehicle["capacity_volume_cm3"])

    oversized_weight = [
        job for job in jobs
        if job["weight_grams"] > max(
            (v["capacity_weight_grams"] for v in vehicles),
            default=0
        )
    ]

    oversized_volume = [
        job for job in jobs
        if job["volume_cm3"] > max(
            (v["capacity_volume_cm3"] for v in vehicles),
            default=0
        )
    ]

    print("\nOrders exceeding individual vehicle weight capacity:",
        len(oversized_weight))

    print("Orders exceeding individual vehicle volume capacity:",
        len(oversized_volume))

    print("====================================")

    print("\n========== CAPACITY CHECK ==========")
    print("Total orders:", len(jobs))
    print("Total weight:", total_weight, "grams")
    print("Total weight capacity:", total_weight_capacity, "grams")
    print("Total volume:", total_volume, "cm3")
    print("Total volume capacity:", total_volume_capacity, "cm3")
    print("Weight sufficient:", total_weight <= total_weight_capacity)
    print("Volume sufficient:", total_volume <= total_volume_capacity)
    print("====================================\n")

    warehouse = prepared["warehouse_location"]

    # OSRM requires (longitude, latitude).
    # Node 0 is the warehouse; subsequent nodes are orders.
    coordinates = [
        (
            warehouse["longitude"],
            warehouse["latitude"],
        )
    ]

    coordinates.extend(
        (
            job["location"][0],
            job["location"][1],
        )
        for job in jobs
    )

    # Retrieve both matrices once so all algorithms use the
    # same road-network data.
    matrix_result = await osrm_client.get_distance_matrix(
        coordinates
    )

    distance_matrix = matrix_result["distances"]
    duration_matrix = matrix_result["durations"]

    # --------------------------------------------------
    # 1. Baseline route: preserve the original order
    # --------------------------------------------------
    initial_route = list(range(len(coordinates))) + [0]

    initial_distance = calculate_route_distance(
        initial_route,
        distance_matrix,
    )

    initial_duration = calculate_route_duration(
        initial_route,
        duration_matrix,
    )

    # --------------------------------------------------
    # 2. Existing 2-opt algorithm
    # --------------------------------------------------
    two_opt_started = perf_counter()

    optimized_route = two_opt(
        initial_route,
        distance_matrix,
    )

    two_opt_runtime = perf_counter() - two_opt_started

    optimized_distance = calculate_route_distance(
        optimized_route,
        distance_matrix,
    )

    optimized_duration = calculate_route_duration(
        optimized_route,
        duration_matrix,
    )

    two_opt_saved, two_opt_improvement = calculate_improvement(
        initial_distance,
        optimized_distance,
    )

    
    # --------------------------------------------------
    # 3. Multi-Vehicle OR-Tools + Guided Local Search
    # --------------------------------------------------
    # 1. Original OR-Tools + GLS (distance-only)
    algorithm_errors = {}
    try:
        (
            ortools_distance_routes,
            ortools_distance_only_runtime,
        ) = solve_with_ortools_gls(
            distance_matrix=distance_matrix,
            jobs=jobs,
            vehicles=prepared["vehicles"],
            time_limit_seconds=5,
        )
        if capture_algorithm_errors:
            _validate_ortools_batch_routes(
                ortools_distance_routes,
                jobs,
                prepared["vehicles"],
            )
    except Exception as exc:
        if not capture_algorithm_errors:
            raise
        logger.exception("Original OR-Tools + GLS batch optimization failed.")
        algorithm_errors["ortools_distance_only"] = (
            f"{type(exc).__name__}: {exc}"
        )
        ortools_distance_routes = []
        ortools_distance_only_runtime = 0.0

    # 2. Hybrid OR-Tools + GLS (distance + duration balancing)
    try:
        ortools_routes, ortools_runtime = solve_with_ortools_gls_hybrid(
            distance_matrix=distance_matrix,
            duration_matrix=duration_matrix,
            jobs=jobs,
            vehicles=prepared["vehicles"],
            time_limit_seconds=5,
            duration_span_coefficient=1,
        )
        if capture_algorithm_errors:
            _validate_ortools_batch_routes(
                ortools_routes,
                jobs,
                prepared["vehicles"],
            )
    except Exception as exc:
        if not capture_algorithm_errors:
            raise
        logger.exception("Hybrid OR-Tools + GLS batch optimization failed.")
        algorithm_errors["ortools_hybrid"] = f"{type(exc).__name__}: {exc}"
        ortools_routes = []
        ortools_runtime = 0.0
    # Calculate metrics separately for every vehicle.
    
    # Calculate metrics separately for every vehicle.
    vehicle_route_results = []

    hybrid_distance = 0.0
    hybrid_duration = 0.0

    # Create a lookup for order details using their node positions.
    vehicle_lookup = {
        vehicle["vehicle_id"]: vehicle
        for vehicle in vehicles
    }

    job_weight_by_node = {
        index + 1: job["weight_grams"]
        for index, job in enumerate(jobs)
    }

    job_volume_by_node = {
        index + 1: job["volume_cm3"]
        for index, job in enumerate(jobs)
    }


    for vehicle_route in ortools_routes:
        route = vehicle_route["route"]

        route_distance = calculate_route_distance(
            route,
            distance_matrix,
        )

        route_duration = calculate_route_duration(
            route,
            duration_matrix,
        )

            # Calculate assigned weight and volume.
        assigned_weight = sum(
            job_weight_by_node[node]
            for node in route
            if node != 0
        )

        assigned_volume = sum(
            job_volume_by_node[node]
            for node in route
            if node != 0
        )

        vehicle = vehicle_lookup[vehicle_route["vehicle_id"]]

        weight_capacity = vehicle["capacity_weight_grams"]
        volume_capacity = vehicle["capacity_volume_cm3"]

        weight_utilization = (
            assigned_weight / weight_capacity * 100
            if weight_capacity > 0 else 0
        )

        volume_utilization = (
            assigned_volume / volume_capacity * 100
            if volume_capacity > 0 else 0
        )


        hybrid_distance += route_distance
        hybrid_duration += route_duration

        vehicle_route_results.append({
            "vehicle_id": vehicle_route["vehicle_id"],
            "driver_id": vehicle_route["driver_id"],
            "stops": describe_optimized_route(
                route,
                jobs,
                warehouse,
            ),
            "distance_metres": round(route_distance, 2),
            "duration_seconds": round(route_duration, 2),
            "assigned_weight_grams": assigned_weight,
            "assigned_volume_cm3": assigned_volume,

            "weight_capacity_grams": weight_capacity,
            "volume_capacity_cm3": volume_capacity,

            "weight_utilization_percent": round(
                weight_utilization, 2
            ),
            "volume_utilization_percent": round(
                volume_utilization, 2
            )
        })

    # --------------------------------------------------
    # Calculate results for Original OR-Tools (Distance Only)
    # --------------------------------------------------

    ortools_distance_only = 0
    ortools_duration_only = 0
    

    for vehicle_route in ortools_distance_routes:

        route = vehicle_route["route"]

        route_distance = calculate_route_distance(
            route,
            distance_matrix,
        )

        route_duration = calculate_route_duration(
            route,
            duration_matrix,
        )

        ortools_distance_only += route_distance
        ortools_duration_only += route_duration

    # Calculate improvement for original distance-only solver
    ortools_distance_only_saved, ortools_distance_only_improvement = (
        calculate_improvement(
            initial_distance,
            ortools_distance_only,
        )
    )

    ortools_saved, ortools_improvement = calculate_improvement(
    initial_distance,
    hybrid_distance,
    )   

    # --------------------------------------------------
    # VROOM Multi-Vehicle Optimization
    # --------------------------------------------------
    vroom_input, job_id_map, vehicle_id_map = build_vroom_input(
        prepared,
        jobs,
        vehicles,
    )

    try:
        vroom_execution = await run_vroom(vroom_input)
        vroom_result = vroom_execution["result"]
        vroom_runtime = vroom_execution["runtime_seconds"]
        if capture_algorithm_errors:
            _validate_vroom_batch_routes(
                vroom_result,
                jobs,
                job_id_map,
                vehicle_id_map,
                vehicles,
            )
    except Exception as exc:
        if not capture_algorithm_errors:
            raise
        logger.exception("VROOM batch optimization failed.")
        algorithm_errors["vroom"] = f"{type(exc).__name__}: {exc}"
        vroom_result = {}
        vroom_runtime = 0.0

    print("\n========== VROOM DEBUG ==========")
    print("VROOM summary:", vroom_result.get("summary"))
    print("VROOM first route:", vroom_result.get("routes", [{}])[0])
    print("================================\n")

    vroom_routes = []
    vroom_distance = 0.0
    vroom_duration = 0.0

    for route in vroom_result.get("routes", []):
        vroom_vehicle_id = route["vehicle"]
        original_vehicle = vehicle_id_map[vroom_vehicle_id]

        assigned_job_ids = [
            step["id"]
            for step in route.get("steps", [])
            if step.get("type") == "job"
        ]

        assigned_jobs = [
            job_id_map[job_id]
            for job_id in assigned_job_ids
        ]

        assigned_weight = sum(
            job["weight_grams"] for job in assigned_jobs
        )

        assigned_volume = sum(
            job["volume_cm3"] for job in assigned_jobs
        )

        weight_capacity = original_vehicle["capacity_weight_grams"]
        volume_capacity = original_vehicle["capacity_volume_cm3"]

        weight_utilization = (
            assigned_weight / weight_capacity * 100
            if weight_capacity > 0 else 0
        )

        volume_utilization = (
            assigned_volume / volume_capacity * 100
            if volume_capacity > 0 else 0
        )

        stops = []

        for step in route.get("steps", []):
            if step["type"] in ("start", "end"):
                stop: dict[str, object] = {"type": "warehouse"}
                if include_vroom_depot_coordinates:
                    stop["depot_endpoint"] = step["type"]
                    location = step.get("location")
                    if isinstance(location, (list, tuple)) and len(location) == 2:
                        stop.update({
                            "latitude": location[1],
                            "longitude": location[0],
                        })
                stops.append(stop)

            elif step["type"] == "job":
                original_job = job_id_map[step["id"]]

                stops.append({
                    "type": "order",
                    "order_id": original_job["order_id"],
                })

        # Calculate VROOM route distance using the shared OSRM matrix.
        # Warehouse is index 0; VROOM job IDs match matrix indices.
        route_node_indices = [0] + assigned_job_ids + [0]

        route_distance = sum(
            distance_matrix[route_node_indices[i]][route_node_indices[i + 1]]
            for i in range(len(route_node_indices) - 1)
        )

        route_duration = route.get("duration", 0)

        vroom_distance += route_distance
        vroom_duration += route_duration

        vroom_routes.append({
            "vehicle_id": original_vehicle["vehicle_id"],
            "driver_id": original_vehicle["driver_id"],
            "stops": stops,
            "distance_metres": round(route_distance, 2),
            "duration_seconds": round(route_duration, 2),
            "assigned_weight_grams": assigned_weight,
            "assigned_volume_cm3": assigned_volume,
            "weight_capacity_grams": weight_capacity,
            "volume_capacity_cm3": volume_capacity,
            "weight_utilization_percent": round(
                weight_utilization, 2
            ),
            "volume_utilization_percent": round(
                volume_utilization, 2
            ),
        })

    vroom_unassigned_orders = []

    for item in vroom_result.get("unassigned", []):
        original_job = job_id_map.get(item["id"])

        if original_job:
            vroom_unassigned_orders.append({
                "order_id": original_job["order_id"],
                "reason": item.get(
                    "description",
                    "Not assigned",
                ),
            })

    # Keep existing API response fields mapped to hybrid results.
    ortools_distance = hybrid_distance
    ortools_duration = hybrid_duration

    # --------------------------------------------------
    # 4. Return comparable results
    # --------------------------------------------------
    response = {
        "status": "optimization_preview_ready",
        "warehouse_id": str(warehouse_id),
        "warehouse_location": warehouse,

        "orders_considered": prepared.get(
            "orders_considered", len(jobs)
        ),
        "jobs_prepared": len(jobs),
        "orders_rejected": prepared.get(
            "orders_rejected", []
        ),
        "vehicles_prepared": prepared.get(
            "vehicles_prepared", 0
        ),

        # Baseline
        "initial_route": describe_route(
            initial_route, jobs
        ),
        "initial_distance_metres": round(
            initial_distance, 2
        ),
        "initial_duration_seconds": round(
            initial_duration, 2
        ),

        # 2-opt
        "optimized_route": describe_route(
            optimized_route, jobs
        ),
        "optimized_distance_metres": round(
            optimized_distance, 2
        ),
        "optimized_duration_seconds": round(
            optimized_duration, 2
        ),
        "distance_saved_metres": round(
            two_opt_saved, 2
        ),
        "improvement_percent": round(
            two_opt_improvement, 2
        ),
        "two_opt_runtime_seconds": round(
            two_opt_runtime, 6
        ),

        # Multi-Vehicle OR-Tools + GLS
        # Original OR-Tools + GLS (Distance Only)
        "ortools_distance_only_metres": round(
            ortools_distance_only, 2
        ),

        "ortools_distance_only_duration_seconds": round(
            ortools_duration_only, 2
        ),

        "ortools_distance_only_improvement_percent": round(
            ortools_distance_only_improvement, 2
        ),

        "ortools_distance_only_runtime_seconds": round(
            ortools_distance_only_runtime, 6
        ),

        "ortools_routes": vehicle_route_results,

        # VROOM Multi-Vehicle Optimization
        "vroom_routes": vroom_routes,

        "vroom_distance_metres": round(
            vroom_distance, 2
        ),

        "vroom_duration_seconds": round(
            vroom_duration, 2
        ),

        "vroom_runtime_seconds": round(
            vroom_runtime, 6
        ),

        "vroom_unassigned_orders": vroom_unassigned_orders,

        "ortools_distance_metres": round(
            ortools_distance, 2
        ),

        "ortools_duration_seconds": round(
            ortools_duration, 2
        ),

        "ortools_distance_saved_metres": round(
            ortools_saved, 2
        ),

        "ortools_improvement_percent": round(
            ortools_improvement, 2
        ),

        "ortools_runtime_seconds": round(
            ortools_runtime, 6
        ),

        # Hybrid OR-Tools + GLS (Distance + Duration Balancing)
        "hybrid_distance_metres": round(
            hybrid_distance, 2
        ),

        "hybrid_duration_seconds": round(
            hybrid_duration, 2
        ),

        "hybrid_improvement_percent": round(
            ortools_improvement, 2
        ),

        "hybrid_runtime_seconds": round(
            ortools_runtime, 6
        ),

        "message": (
            "Preview only. Baseline, 2-opt, OR-Tools + GLS, "
            "and VROOM were evaluated. OR-Tools uses the "
            "prepared OSRM matrices, while VROOM uses the "
            "local OSRM bridge. No production records were modified."
        ),
    }
    if capture_algorithm_errors:
        response["algorithm_errors"] = algorithm_errors
        if algorithm_errors:
            response["status"] = "optimization_preview_partial"
    return response