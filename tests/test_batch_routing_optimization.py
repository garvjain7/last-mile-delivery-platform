import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

from app.services.batch_assignment import BatchDefinition
from app.services.batch_routing_optimization import (
    preview_batch_route_optimization,
)
from app.services.routing_optimization import preview_route_optimization


WAREHOUSE_ID = UUID("00000000-0000-0000-0000-000000000001")
WAREHOUSE = {"latitude": 47.0, "longitude": -122.0}
JOBS = [
    {
        "order_id": "order-1",
        "location": [-122.1, 47.1],
        "weight_grams": 100,
        "volume_cm3": 100,
    }
]


def vehicle(vehicle_id, driver_id, weight=1000, volume=1000):
    return {
        "vehicle_id": vehicle_id,
        "driver_id": driver_id,
        "capacity_weight_grams": weight,
        "capacity_volume_cm3": volume,
    }


def prepared(vehicle_rows, jobs=None):
    prepared_jobs = [dict(job) for job in (jobs or JOBS)]
    return {
        "status": "ready_for_payload_build",
        "warehouse_id": str(WAREHOUSE_ID),
        "warehouse_location": WAREHOUSE,
        "orders_considered": len(prepared_jobs),
        "jobs_prepared": len(prepared_jobs),
        "orders_rejected": [],
        "vehicles_prepared": len(vehicle_rows),
        "jobs": prepared_jobs,
        "vehicles": list(vehicle_rows),
    }


def assignment(batch_number, selected_vehicle, prepared_inputs=None):
    return {
        "batch_number": batch_number,
        "batch_index": batch_number - 1,
        "offset": batch_number - 1,
        "requested_order_count": 1,
        "prepared_order_count": 1,
        "rejected_order_count": 0,
        "status": "assigned",
        "selected_vehicle_id": selected_vehicle["vehicle_id"],
        "selected_driver_id": selected_vehicle["driver_id"],
        "batch_total_weight_grams": 100,
        "batch_total_volume_cm3": 100,
        "vehicle_weight_capacity_grams": (
            selected_vehicle["capacity_weight_grams"]
        ),
        "vehicle_volume_capacity_cm3": (
            selected_vehicle["capacity_volume_cm3"]
        ),
        "weight_utilization_percent": 10.0,
        "volume_utilization_percent": 10.0,
        "reason": None,
        "_prepared_inputs": prepared_inputs or prepared([selected_vehicle]),
    }


def preview_result():
    return {
        "algorithm_errors": {},
        "initial_distance_metres": 200,
        "initial_duration_seconds": 20,
        "optimized_distance_metres": 200,
        "optimized_duration_seconds": 20,
        "improvement_percent": 0,
        "two_opt_runtime_seconds": 0.001,
        "ortools_distance_only_metres": 200,
        "ortools_distance_only_duration_seconds": 20,
        "ortools_distance_only_improvement_percent": 0,
        "ortools_distance_only_runtime_seconds": 0.01,
        "ortools_routes": [],
        "hybrid_distance_metres": 200,
        "hybrid_duration_seconds": 20,
        "hybrid_improvement_percent": 0,
        "hybrid_runtime_seconds": 0.01,
        "vroom_routes": [],
        "vroom_unassigned_orders": [],
        "vroom_distance_metres": 200,
        "vroom_duration_seconds": 20,
        "vroom_runtime_seconds": 0.01,
    }


class BatchRoutingOptimizationTests(unittest.IsolatedAsyncioTestCase):
    def optimizer_mocks(
        self,
        original_error=None,
        vroom_error=None,
        jobs=None,
        route_vehicle_id=None,
    ):
        calls = {"ortools": [], "hybrid": [], "vroom": []}
        job_rows = jobs or JOBS
        matrix = [
            [0 if row == column else 100 for column in range(len(job_rows) + 1)]
            for row in range(len(job_rows) + 1)
        ]

        def solver(name, error):
            def solve(**kwargs):
                calls[name].append(kwargs["vehicles"])
                if error is not None:
                    raise error
                selected = kwargs["vehicles"][0]
                return ([{
                    "vehicle_id": route_vehicle_id or selected["vehicle_id"],
                    "driver_id": selected["driver_id"],
                    "route": [0, *range(1, len(kwargs["jobs"]) + 1), 0],
                }], 0.01)

            return solve

        vroom_response = {
            "result": {
                "routes": [{
                    "vehicle": 1,
                    "steps": (
                        [{"type": "start"}]
                        + [
                            {"type": "job", "id": index}
                            for index in range(1, len(job_rows) + 1)
                        ]
                        + [{"type": "end"}]
                    ),
                    "duration": 20,
                }],
                "unassigned": [],
            },
            "runtime_seconds": 0.01,
        }
        vroom_mock = AsyncMock(side_effect=vroom_error)
        if vroom_error is None:
            vroom_mock.return_value = vroom_response

        async def matrix_result(_coordinates):
            return {
                "distances": matrix,
                "durations": matrix,
            }

        patches = [
            patch(
                "app.services.routing_optimization.osrm_client.get_distance_matrix",
                new=AsyncMock(side_effect=matrix_result),
            ),
            patch(
                "app.services.routing_optimization.two_opt",
                side_effect=lambda route, _matrix: route,
            ),
            patch(
                "app.services.routing_optimization.solve_with_ortools_gls",
                side_effect=solver("ortools", original_error),
            ),
            patch(
                "app.services.routing_optimization.solve_with_ortools_gls_hybrid",
                side_effect=solver("hybrid", None),
            ),
            patch(
                "app.services.routing_optimization.run_vroom",
                new=vroom_mock,
            ),
        ]
        return calls, patches

    async def test_one_selected_vehicle_reaches_both_optimizers(self):
        selected = vehicle("vehicle-a", "driver-a", weight=321, volume=654)
        jobs = [
            JOBS[0],
            {
                "order_id": "order-2",
                "location": [-122.2, 47.2],
                "weight_grams": 100,
                "volume_cm3": 100,
            },
        ]
        input_data = prepared([selected], jobs)
        calls, patches = self.optimizer_mocks(jobs=jobs)

        with patches[0], patches[1], patches[2], patches[3], patches[4] as vroom:
            result = await preview_route_optimization(
                WAREHOUSE_ID,
                max_orders=2,
                prepared_inputs=input_data,
                vehicles_override=[selected],
                capture_algorithm_errors=True,
            )

        self.assertEqual(calls["ortools"], [[selected]])
        self.assertEqual(calls["hybrid"], [[selected]])
        vroom_vehicles = vroom.await_args.args[0]["vehicles"]
        self.assertEqual(len(vroom_vehicles), 1)
        self.assertEqual(vroom_vehicles[0]["capacity"], [321, 654])
        self.assertEqual([
            stop["order_id"]
            for stop in result["ortools_routes"][0]["stops"]
            if stop["type"] == "order"
        ], ["order-1", "order-2"])
        self.assertEqual([
            stop["order_id"]
            for stop in result["vroom_routes"][0]["stops"]
            if stop["type"] == "order"
        ], ["order-1", "order-2"])
        self.assertEqual(result["algorithm_errors"], {})

    async def test_two_batches_receive_distinct_selected_vehicles(self):
        vehicle_a = vehicle("vehicle-a", "driver-a")
        vehicle_b = vehicle("vehicle-b", "driver-b")
        batches = [BatchDefinition(1, 0, 1), BatchDefinition(2, 1, 1)]
        second_prepared = prepared([vehicle_b])
        second_prepared["jobs"][0]["order_id"] = "order-2"
        planner = AsyncMock(return_value=[
            assignment(1, vehicle_a),
            assignment(2, vehicle_b, second_prepared),
        ])
        optimizer_calls = []

        async def optimizer(**kwargs):
            optimizer_calls.append(kwargs["vehicles_override"])
            return preview_result()

        with (
            patch(
                "app.services.batch_routing_optimization.plan_batch_assignments",
                new=planner,
            ),
            patch(
                "app.services.batch_routing_optimization.preview_route_optimization",
                new=optimizer,
            ),
        ):
            result = await preview_batch_route_optimization(WAREHOUSE_ID, batches)

        planner.assert_awaited_once_with(
            WAREHOUSE_ID,
            batches,
            include_prepared_data=True,
        )
        self.assertEqual(
            [[item["vehicle_id"] for item in rows] for rows in optimizer_calls],
            [["vehicle-a"], ["vehicle-b"]],
        )
        self.assertEqual(
            [item["selected_vehicle_id"] for item in result["results"]],
            ["vehicle-a", "vehicle-b"],
        )

    async def test_unassignable_batch_never_reaches_an_optimizer(self):
        batches = [BatchDefinition(1, 0, 1)]
        planner = AsyncMock(return_value=[{
            "batch_number": 1,
            "batch_index": 0,
            "offset": 0,
            "requested_order_count": 1,
            "prepared_order_count": 1,
            "rejected_order_count": 0,
            "status": "unassignable",
            "selected_vehicle_id": None,
            "selected_driver_id": None,
            "reason": "No feasible vehicle.",
        }])
        optimizer = AsyncMock()
        with (
            patch(
                "app.services.batch_routing_optimization.plan_batch_assignments",
                new=planner,
            ),
            patch(
                "app.services.batch_routing_optimization.preview_route_optimization",
                new=optimizer,
            ),
        ):
            result = await preview_batch_route_optimization(WAREHOUSE_ID, batches)

        optimizer.assert_not_awaited()
        self.assertEqual(result["results"][0]["assignment_status"], "unassignable")
        self.assertEqual(result["results"][0]["optimization_status"], "skipped")

    async def test_ortools_failure_is_reported_without_losing_assignment(self):
        selected = vehicle("vehicle-a", "driver-a")
        batches = [BatchDefinition(1, 0, 1)]
        planner = AsyncMock(return_value=[
            assignment(1, selected),
        ])
        calls, patches = self.optimizer_mocks(
            original_error=RuntimeError("synthetic OR-Tools failure")
        )

        async def optimizer(**kwargs):
            return await preview_route_optimization(**kwargs)

        with (
            patch(
                "app.services.batch_routing_optimization.plan_batch_assignments",
                new=planner,
            ),
            patch(
                "app.services.batch_routing_optimization.preview_route_optimization",
                new=optimizer,
            ),
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
        ):
            result = await preview_batch_route_optimization(WAREHOUSE_ID, batches)

        batch_result = result["results"][0]
        self.assertEqual(batch_result["selected_vehicle_id"], "vehicle-a")
        self.assertEqual(batch_result["optimization_status"], "partial")
        self.assertIn("synthetic OR-Tools failure", batch_result["errors"][0]["message"])
        self.assertEqual(len(calls["hybrid"]), 1)

    async def test_vroom_failure_does_not_change_selected_vehicle(self):
        selected = vehicle("vehicle-a", "driver-a")
        batches = [BatchDefinition(1, 0, 1)]
        planner = AsyncMock(return_value=[
            assignment(1, selected),
        ])
        calls, patches = self.optimizer_mocks(
            vroom_error=RuntimeError("synthetic VROOM failure")
        )

        async def optimizer(**kwargs):
            return await preview_route_optimization(**kwargs)

        with (
            patch(
                "app.services.batch_routing_optimization.plan_batch_assignments",
                new=planner,
            ),
            patch(
                "app.services.batch_routing_optimization.preview_route_optimization",
                new=optimizer,
            ),
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
        ):
            result = await preview_batch_route_optimization(WAREHOUSE_ID, batches)

        batch_result = result["results"][0]
        self.assertEqual(batch_result["selected_vehicle_id"], "vehicle-a")
        self.assertEqual(batch_result["selected_driver_id"], "driver-a")
        self.assertEqual(batch_result["optimization_status"], "partial")
        self.assertIn("synthetic VROOM failure", batch_result["errors"][0]["message"])
        self.assertEqual(len(calls["ortools"]), 1)

    async def test_routes_for_an_unselected_vehicle_are_rejected(self):
        selected = vehicle("vehicle-a", "driver-a")
        input_data = prepared([selected])
        calls, patches = self.optimizer_mocks(route_vehicle_id="vehicle-other")

        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            result = await preview_route_optimization(
                WAREHOUSE_ID,
                max_orders=1,
                prepared_inputs=input_data,
                vehicles_override=[selected],
                capture_algorithm_errors=True,
            )

        self.assertIn("unselected vehicle", result["algorithm_errors"]["ortools_distance_only"])
        self.assertIn("unselected vehicle", result["algorithm_errors"]["ortools_hybrid"])
        self.assertEqual(result["ortools_routes"], [])

    async def test_existing_single_preview_still_uses_normal_preparation(self):
        vehicles = [
            vehicle("vehicle-a", "driver-a"),
            vehicle("vehicle-b", "driver-b"),
        ]
        input_data = prepared(vehicles)
        calls, patches = self.optimizer_mocks()
        prepare_mock = AsyncMock(return_value=input_data)

        with (
            patch(
                "app.services.routing_optimization.prepare_routing_inputs",
                new=prepare_mock,
            ),
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
        ):
            result = await preview_route_optimization(
                WAREHOUSE_ID,
                max_orders=1,
                offset=0,
            )

        prepare_mock.assert_awaited_once_with(
            warehouse_id=WAREHOUSE_ID,
            max_orders=1,
            offset=0,
        )
        self.assertEqual(len(calls["ortools"][0]), 2)
        self.assertEqual(len(calls["hybrid"][0]), 2)
        self.assertEqual(result["status"], "optimization_preview_ready")
        self.assertNotIn("algorithm_errors", result)


if __name__ == "__main__":
    unittest.main()
