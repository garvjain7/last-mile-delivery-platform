import logging
from typing import Sequence
from uuid import UUID

from app.services.batch_assignment import (
    BatchDefinition,
    plan_batch_assignments,
)
from app.services.routing_optimization import preview_route_optimization

logger = logging.getLogger(__name__)


def _algorithm_result(
    result: dict,
    errors: dict[str, str],
) -> dict:
    original_failed = "ortools_distance_only" in errors
    hybrid_failed = "ortools_hybrid" in errors
    vroom_failed = "vroom" in errors

    return {
        "ortools_gls_results": {
            "original_distance_only": {
                "status": "failed" if original_failed else "completed",
                "distance_metres": (
                    None if original_failed
                    else result["ortools_distance_only_metres"]
                ),
                "duration_seconds": (
                    None if original_failed
                    else result["ortools_distance_only_duration_seconds"]
                ),
                "improvement_percent": (
                    None if original_failed
                    else result["ortools_distance_only_improvement_percent"]
                ),
                "runtime_seconds": (
                    None if original_failed
                    else result["ortools_distance_only_runtime_seconds"]
                ),
            },
            "hybrid": {
                "status": "failed" if hybrid_failed else "completed",
                "routes": [] if hybrid_failed else result["ortools_routes"],
                "distance_metres": (
                    None if hybrid_failed else result["hybrid_distance_metres"]
                ),
                "duration_seconds": (
                    None if hybrid_failed else result["hybrid_duration_seconds"]
                ),
                "improvement_percent": (
                    None if hybrid_failed else result["hybrid_improvement_percent"]
                ),
                "runtime_seconds": (
                    None if hybrid_failed else result["hybrid_runtime_seconds"]
                ),
            },
        },
        "vroom_results": {
            "status": "failed" if vroom_failed else "completed",
            "routes": [] if vroom_failed else result["vroom_routes"],
            "unassigned_orders": (
                [] if vroom_failed else result["vroom_unassigned_orders"]
            ),
            "distance_metres": (
                None if vroom_failed else result["vroom_distance_metres"]
            ),
            "duration_seconds": (
                None if vroom_failed else result["vroom_duration_seconds"]
            ),
            "runtime_seconds": (
                None if vroom_failed else result["vroom_runtime_seconds"]
            ),
        },
        "comparison_metrics": {
            "initial": {
                "distance_metres": result["initial_distance_metres"],
                "duration_seconds": result["initial_duration_seconds"],
            },
            "two_opt": {
                "distance_metres": result["optimized_distance_metres"],
                "duration_seconds": result["optimized_duration_seconds"],
                "improvement_percent": result["improvement_percent"],
                "runtime_seconds": result["two_opt_runtime_seconds"],
            },
            "ortools_distance_only": {
                "distance_metres": (
                    None if original_failed
                    else result["ortools_distance_only_metres"]
                ),
                "duration_seconds": (
                    None if original_failed
                    else result["ortools_distance_only_duration_seconds"]
                ),
                "improvement_percent": (
                    None if original_failed
                    else result["ortools_distance_only_improvement_percent"]
                ),
                "runtime_seconds": (
                    None if original_failed
                    else result["ortools_distance_only_runtime_seconds"]
                ),
            },
            "ortools_hybrid": {
                "distance_metres": (
                    None if hybrid_failed else result["hybrid_distance_metres"]
                ),
                "duration_seconds": (
                    None if hybrid_failed else result["hybrid_duration_seconds"]
                ),
                "improvement_percent": (
                    None if hybrid_failed else result["hybrid_improvement_percent"]
                ),
                "runtime_seconds": (
                    None if hybrid_failed else result["hybrid_runtime_seconds"]
                ),
            },
            "vroom": {
                "distance_metres": (
                    None if vroom_failed else result["vroom_distance_metres"]
                ),
                "duration_seconds": (
                    None if vroom_failed else result["vroom_duration_seconds"]
                ),
                "runtime_seconds": (
                    None if vroom_failed else result["vroom_runtime_seconds"]
                ),
            },
        },
    }


async def preview_batch_route_optimization(
    warehouse_id: UUID,
    batches: Sequence[BatchDefinition],
) -> dict:
    """Run read-only previews using one planner-selected vehicle per batch."""
    assignments = await plan_batch_assignments(
        warehouse_id,
        batches,
        include_prepared_data=True,
    )

    assigned_vehicle_ids = [
        item["selected_vehicle_id"]
        for item in assignments
        if item["status"] == "assigned"
    ]
    if len(assigned_vehicle_ids) != len(set(assigned_vehicle_ids)):
        raise RuntimeError(
            "Batch planner assigned one physical vehicle to multiple batches."
        )

    all_order_ids = []
    for item in assignments:
        if item["status"] == "assigned":
            prepared = item.get("_prepared_inputs")
            if not isinstance(prepared, dict):
                raise RuntimeError(
                    "Batch planner omitted prepared inputs for an assignment."
                )
            all_order_ids.extend(
                str(job["order_id"]) for job in prepared.get("jobs", [])
            )
    if len(all_order_ids) != len(set(all_order_ids)):
        raise RuntimeError("The planned batches contain duplicate order IDs.")

    batch_results = []
    for assignment in assignments:
        result = {
            key: value
            for key, value in assignment.items()
            if not key.startswith("_")
        }
        result["assignment_status"] = assignment["status"]
        prepared = assignment.get("_prepared_inputs")
        if isinstance(prepared, dict):
            result["prepared"] = prepared

        if assignment["status"] != "assigned":
            result.update({
                "optimization_status": "skipped",
                "ortools_gls_results": None,
                "vroom_results": None,
                "comparison_metrics": None,
                "optimization_result": None,
                "errors": [],
            })
            batch_results.append(result)
            continue

        prepared = assignment["_prepared_inputs"]
        jobs = prepared.get("jobs", [])
        vehicles = prepared.get("vehicles", [])
        expected_count = assignment["requested_order_count"]
        order_ids = [str(job["order_id"]) for job in jobs]
        validation_error = None

        if (
            len(jobs) != expected_count
            or prepared.get("orders_rejected")
            or len(order_ids) != len(set(order_ids))
        ):
            validation_error = (
                "Prepared batch is incomplete, rejected, or contains duplicate orders."
            )
        elif len(vehicles) != 1:
            validation_error = (
                "Assigned batch must have exactly one prepared vehicle."
            )
        else:
            selected = vehicles[0]
            weight = sum(job["weight_grams"] for job in jobs)
            volume = sum(job["volume_cm3"] for job in jobs)
            if (
                str(selected["vehicle_id"])
                != str(assignment["selected_vehicle_id"])
                or str(selected["driver_id"])
                != str(assignment["selected_driver_id"])
                or selected["capacity_weight_grams"]
                != assignment["vehicle_weight_capacity_grams"]
                or selected["capacity_volume_cm3"]
                != assignment["vehicle_volume_capacity_cm3"]
                or weight != assignment["batch_total_weight_grams"]
                or volume != assignment["batch_total_volume_cm3"]
                or weight > selected["capacity_weight_grams"]
                or volume > selected["capacity_volume_cm3"]
            ):
                validation_error = (
                    "Prepared vehicle or order loads no longer match the assignment."
                )

        if validation_error:
            result.update({
                "optimization_status": "failed",
                "ortools_gls_results": None,
                "vroom_results": None,
                "comparison_metrics": None,
                "optimization_result": None,
                "errors": [{
                    "stage": "batch_validation",
                    "message": validation_error,
                }],
            })
            batch_results.append(result)
            continue

        try:
            optimization = await preview_route_optimization(
                warehouse_id=warehouse_id,
                max_orders=assignment["requested_order_count"],
                offset=assignment["offset"],
                prepared_inputs=prepared,
                vehicles_override=vehicles,
                capture_algorithm_errors=True,
            )
            result["optimization_result"] = optimization
            algorithm_errors = optimization.get("algorithm_errors", {})
            successful_algorithms = 3 - len(algorithm_errors)
            optimization_status = (
                "completed"
                if not algorithm_errors
                else "partial" if successful_algorithms else "failed"
            )
            result.update(_algorithm_result(optimization, algorithm_errors))
            result["optimization_status"] = optimization_status
            result["errors"] = [
                {"stage": algorithm, "message": message}
                for algorithm, message in algorithm_errors.items()
            ]
        except Exception as exc:
            logger.exception(
                "Batch %s optimization preview failed.",
                assignment["batch_number"],
            )
            result.update({
                "optimization_status": "failed",
                "ortools_gls_results": None,
                "vroom_results": None,
                "comparison_metrics": None,
                "optimization_result": None,
                "errors": [{
                    "stage": "preview_pipeline",
                    "message": f"{type(exc).__name__}: {exc}",
                }],
            })

        batch_results.append(result)

    has_preview_failures = any(
        item["assignment_status"] == "unassignable"
        or item["optimization_status"] in ("partial", "failed")
        for item in batch_results
    )
    return {
        "status": (
            "batch_optimization_preview_partial"
            if has_preview_failures
            else "batch_optimization_preview_ready"
        ),
        "warehouse_id": str(warehouse_id),
        "batch_count": len(batch_results),
        "results": batch_results,
    }
