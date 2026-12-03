from contextlib import ExitStack, contextmanager
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

from pydantic import ValidationError

from app.api.routing import optimize_global_routing_preview, router
from app.schemas.routing import (
    GlobalRoutingPreviewRequest,
    GlobalRoutingPreviewResponse,
)
from app.services.global_trip_optimization import (
    preview_global_trip_optimization,
)


WAREHOUSE_ONE = "00000000-0000-0000-0000-000000000001"
WAREHOUSE_TWO = "00000000-0000-0000-0000-000000000002"
INACTIVE_WAREHOUSE = "00000000-0000-0000-0000-000000000003"


def warehouse(warehouse_id, latitude, longitude):
    return {
        "id": warehouse_id,
        "code": f"WH-{warehouse_id[-1]}",
        "name": f"Warehouse {warehouse_id[-1]}",
        "is_active": True,
        "latitude": latitude,
        "longitude": longitude,
        "coordinates_valid": True,
    }


def make_job(
    order_id,
    warehouse_id=WAREHOUSE_ONE,
    weight=1,
    volume=1,
    location=None,
):
    if location is None:
        location = [-122.1, 47.1]
    return {
        "order_id": order_id,
        "warehouse_id": warehouse_id,
        "warehouse_code": f"WH-{warehouse_id[-1]}",
        "location": location,
        "latitude": location[1],
        "longitude": location[0],
        "weight_grams": weight,
        "volume_cm3": volume,
        "weight_kg": weight / 1000,
        "volume_m3": volume / 1_000_000,
        "late_delivery": False,
        "time_window": None,
    }


def make_vehicle(
    vehicle_id,
    driver_id,
    home_warehouse_id=WAREHOUSE_ONE,
    weight_capacity=1000,
    volume_capacity=1000,
):
    locations = {
        WAREHOUSE_ONE: {"latitude": 47.0, "longitude": -122.0},
        WAREHOUSE_TWO: {"latitude": 48.0, "longitude": -123.0},
    }
    return {
        "vehicle_id": vehicle_id,
        "driver_id": driver_id,
        "home_warehouse_id": home_warehouse_id,
        "home_warehouse_code": f"WH-{home_warehouse_id[-1]}",
        "home_warehouse_location": locations[home_warehouse_id],
        "vehicle_type": "van",
        "capacity_weight_grams": weight_capacity,
        "capacity_volume_cm3": volume_capacity,
        "max_weight_kg": weight_capacity / 1000,
        "max_volume_m3": volume_capacity / 1_000_000,
    }


def make_prepared(
    jobs,
    vehicles=None,
    rejected=None,
    inactive_warehouse_orders=None,
):
    rejected = rejected or []
    inactive_warehouse_orders = inactive_warehouse_orders or []
    vehicle_rows = vehicles or [
        make_vehicle("vehicle-1", "driver-1")
    ]
    driver_rows = [
        {
            "driver_id": vehicle_row["driver_id"],
            "vehicle_id": vehicle_row["vehicle_id"],
            "home_warehouse_id": vehicle_row["home_warehouse_id"],
            "home_warehouse_code": vehicle_row["home_warehouse_code"],
        }
        for vehicle_row in vehicle_rows
    ]
    pending_orders = [
        {
            "order_id": job["order_id"],
            "warehouse_id": job["warehouse_id"],
            "latitude": job["latitude"],
            "longitude": job["longitude"],
            "weight_kg": job["weight_kg"],
            "volume_m3": job["volume_m3"],
            "preparation_status": "prepared",
        }
        for job in jobs
    ]
    for rejected_order in rejected:
        pending_orders.append({
            "order_id": rejected_order["order_id"],
            "warehouse_id": rejected_order["warehouse_id"],
            "latitude": None,
            "longitude": None,
            "weight_kg": None,
            "volume_m3": None,
            "preparation_status": "rejected",
            "reason": rejected_order["reason"],
        })
    return {
        "status": "global_preparation_complete",
        "warehouses": [
            warehouse(WAREHOUSE_ONE, 47.0, -122.0),
            warehouse(WAREHOUSE_TWO, 48.0, -123.0),
        ],
        "pending_orders": pending_orders,
        "inactive_warehouse_orders": [
            dict(item) for item in inactive_warehouse_orders
        ],
        "jobs": [dict(job) for job in jobs],
        "eligible_drivers": driver_rows,
        "vehicles": vehicle_rows,
        "rejected_orders": [dict(item) for item in rejected],
        "counts": {
            "active_warehouses": 2,
            "pending_orders": len(pending_orders),
            "inactive_warehouse_orders": len(inactive_warehouse_orders),
            "prepared_orders": len(jobs),
            "rejected_orders": len(rejected),
            "eligible_drivers": len(driver_rows),
            "eligible_vehicles": len(vehicle_rows),
        },
    }


@contextmanager
def mocked_optimization_engines(
    hybrid_error=None,
    vroom_error=None,
    ortools_driver_override=None,
    vroom_start_location_override=None,
    vroom_end_location_override=None,
    omit_vroom_start_location=False,
    omit_vroom_end_location=False,
):
    calls = {
        "coordinates": [],
        "distance_only": [],
        "hybrid": [],
        "vroom_inputs": [],
    }

    async def get_matrix(coordinates):
        calls["coordinates"].append(list(coordinates))
        size = len(coordinates)
        matrix = [
            [0 if row == column else 100 for column in range(size)]
            for row in range(size)
        ]
        return {"distances": matrix, "durations": matrix}

    def solver(call_list, error=None):
        def solve(**kwargs):
            call_list.append(kwargs)
            if error is not None:
                raise error
            vehicle_row = kwargs["vehicles"][0]
            return ([{
                "vehicle_id": vehicle_row["vehicle_id"],
                "driver_id": (
                    ortools_driver_override or vehicle_row["driver_id"]
                ),
                "route": [
                    0,
                    *range(1, len(kwargs["jobs"]) + 1),
                    0,
                ],
            }], 0.01)

        return solve

    async def run_vroom(input_data):
        calls["vroom_inputs"].append(input_data)
        if vroom_error is not None:
            raise vroom_error
        job_steps = [
            {"type": "job", "id": job["id"]}
            for job in input_data["jobs"]
        ]
        start_step = {"type": "start"}
        end_step = {"type": "end"}
        if not omit_vroom_start_location:
            start_step["location"] = (
                vroom_start_location_override
                if vroom_start_location_override is not None
                else input_data["vehicles"][0]["start"]
            )
        if not omit_vroom_end_location:
            end_step["location"] = (
                vroom_end_location_override
                if vroom_end_location_override is not None
                else input_data["vehicles"][0]["end"]
            )
        return {
            "result": {
                "routes": [{
                    "vehicle": input_data["vehicles"][0]["id"],
                    "steps": [
                        start_step,
                        *job_steps,
                        end_step,
                    ],
                    "duration": 20,
                }],
                "unassigned": [],
            },
            "runtime_seconds": 0.01,
        }

    with ExitStack() as stack:
        stack.enter_context(patch("builtins.print"))
        stack.enter_context(patch(
            "app.services.routing_optimization.osrm_client.get_distance_matrix",
            new=AsyncMock(side_effect=get_matrix),
        ))
        stack.enter_context(patch(
            "app.services.routing_optimization.two_opt",
            side_effect=lambda route, _matrix: route,
        ))
        stack.enter_context(patch(
            "app.services.routing_optimization.solve_with_ortools_gls",
            side_effect=solver(calls["distance_only"]),
        ))
        stack.enter_context(patch(
            "app.services.routing_optimization.solve_with_ortools_gls_hybrid",
            side_effect=solver(calls["hybrid"], hybrid_error),
        ))
        stack.enter_context(patch(
            "app.services.routing_optimization.run_vroom",
            new=AsyncMock(side_effect=run_vroom),
        ))
        yield calls


class GlobalTripOptimizationTests(unittest.IsolatedAsyncioTestCase):
    async def call_global_preview(self, prepared):
        with patch(
            "app.services.global_trip_optimization.prepare_global_routing_inputs",
            new=AsyncMock(return_value=prepared),
        ):
            return await preview_global_trip_optimization()

    async def test_cross_warehouse_trip_uses_home_depot_and_engine_inputs(self):
        jobs = [
            make_job(
                "order-two",
                WAREHOUSE_TWO,
                2,
                3,
                [-123.2, 48.2],
            ),
            make_job(
                "order-one",
                WAREHOUSE_ONE,
                3,
                2,
                [-122.2, 47.2],
            ),
        ]
        vehicle_row = make_vehicle(
            "vehicle-1",
            "representative-driver",
            WAREHOUSE_TWO,
            weight_capacity=20,
            volume_capacity=20,
        )
        prepared = make_prepared(jobs, [vehicle_row])
        prepared["eligible_drivers"][0]["driver_id"] = "driver-1"

        with mocked_optimization_engines() as calls:
            result = await self.call_global_preview(prepared)

        GlobalRoutingPreviewResponse.model_validate(result)
        trip = result["trips"][0]
        self.assertEqual(set(trip["order_ids"]), {"order-one", "order-two"})
        self.assertEqual(trip["home_warehouse_id"], WAREHOUSE_TWO)
        self.assertEqual(trip["vehicle_id"], "vehicle-1")
        self.assertEqual(trip["driver_id"], "driver-1")
        self.assertEqual(trip["optimization_status"], "completed")
        self.assertEqual(trip["optimizer_status"], {
            "ortools_distance_only": "completed",
            "ortools_hybrid": "completed",
            "vroom": "completed",
        })

        order_lookup = {job["order_id"]: job for job in jobs}
        expected_job_order = [
            order_lookup[order_id] for order_id in trip["order_ids"]
        ]
        self.assertEqual(
            calls["coordinates"][0],
            [
                (-123.0, 48.0),
                *[
                    (job["location"][0], job["location"][1])
                    for job in expected_job_order
                ],
            ],
        )
        for solver_calls in (calls["distance_only"], calls["hybrid"]):
            solver_input = solver_calls[0]
            self.assertEqual(
                [job["order_id"] for job in solver_input["jobs"]],
                trip["order_ids"],
            )
            self.assertEqual(solver_input["vehicles"], [{
                "vehicle_id": "vehicle-1",
                "driver_id": "driver-1",
                "capacity_weight_grams": 20,
                "capacity_volume_cm3": 20,
            }])

        vroom_input = calls["vroom_inputs"][0]
        self.assertEqual(vroom_input["vehicles"], [{
            "id": 1,
            "start": [-123.0, 48.0],
            "end": [-123.0, 48.0],
            "capacity": [20, 20],
        }])
        self.assertEqual(
            [job["location"] for job in vroom_input["jobs"]],
            [job["location"] for job in expected_job_order],
        )
        self.assertEqual(
            [job["delivery"] for job in vroom_input["jobs"]],
            [[job["weight_grams"], job["volume_cm3"]]
             for job in expected_job_order],
        )
        self.assertEqual(result["order_coverage"]["exact_once"], True)
        self.assertEqual(result["order_coverage"]["accounted_order_count"], 2)

    async def test_inactive_warehouse_orders_are_accounted_separately(self):
        inactive_orders = [{
            "order_id": "inactive-order",
            "warehouse_id": INACTIVE_WAREHOUSE,
            "reason": "warehouse_inactive",
        }]
        prepared = make_prepared(
            [make_job("active-order")],
            inactive_warehouse_orders=inactive_orders,
        )

        with mocked_optimization_engines():
            result = await self.call_global_preview(prepared)

        self.assertEqual(result["order_coverage"]["pending_order_count"], 1)
        self.assertEqual(
            result["order_coverage"]["active_pending_order_count"],
            1,
        )
        self.assertEqual(result["order_coverage"]["exact_once"], True)
        self.assertEqual(
            result["order_coverage"]["inactive_warehouse_order_ids"],
            ["inactive-order"],
        )
        self.assertEqual(
            result["order_coverage"]["inactive_warehouse_order_count"],
            1,
        )
        self.assertEqual(result["inactive_warehouse_orders"], inactive_orders)
        self.assertEqual(result["counts"]["inactive_warehouse_orders"], 1)
        self.assertEqual(result["rejected_orders"], [])
        self.assertEqual(result["unassigned_orders"], [])
        self.assertEqual(
            result["order_coverage"]["optimized_order_ids"],
            ["active-order"],
        )

    async def test_vroom_wrong_start_or_end_depot_fails_validation(self):
        prepared = make_prepared([make_job("order-a")])
        overrides = [
            {"vroom_start_location_override": [-123.0, 48.0]},
            {"vroom_end_location_override": [-123.0, 48.0]},
        ]

        for override in overrides:
            with self.subTest(override=override):
                with mocked_optimization_engines(**override):
                    result = await self.call_global_preview(prepared)

                trip = result["trips"][0]
                self.assertEqual(trip["optimizer_status"]["vroom"], "failed")
                self.assertIn(
                    "vroom_validation",
                    [error["stage"] for error in trip["errors"]],
                )
                self.assertEqual(
                    result["order_coverage"]["partially_optimized_order_ids"],
                    ["order-a"],
                )
                self.assertEqual(result["order_coverage"]["exact_once"], True)

    async def test_vroom_missing_depot_coordinates_reports_validation_limitation(self):
        prepared = make_prepared([make_job("order-a")])

        with mocked_optimization_engines(
            omit_vroom_start_location=True,
        ):
            result = await self.call_global_preview(prepared)

        trip = result["trips"][0]
        self.assertEqual(trip["optimizer_status"]["vroom"], "failed")
        validation_error = next(
            error for error in trip["errors"]
            if error["stage"] == "vroom_validation"
        )
        self.assertIn("cannot be verified", validation_error["message"])

    async def test_more_than_thirty_orders_are_optimized_in_sequential_trips(self):
        jobs = [
            make_job(f"order-{index:02d}", weight=1, volume=1)
            for index in range(31)
        ]
        vehicle_row = make_vehicle(
            "vehicle-1",
            "driver-1",
            weight_capacity=100,
            volume_capacity=100,
        )
        prepared = make_prepared(jobs, [vehicle_row])

        with mocked_optimization_engines() as calls:
            result = await self.call_global_preview(prepared)

        self.assertEqual(
            [trip["trip_sequence"] for trip in result["trips"]],
            [1, 2],
        )
        self.assertEqual(
            [len(trip["order_ids"]) for trip in result["trips"]],
            [30, 1],
        )
        self.assertEqual(
            [len(call["jobs"]) for call in calls["distance_only"]],
            [30, 1],
        )
        all_trip_orders = [
            order_id
            for trip in result["trips"]
            for order_id in trip["order_ids"]
        ]
        self.assertCountEqual(
            all_trip_orders,
            [job["order_id"] for job in jobs],
        )
        self.assertEqual(len(all_trip_orders), len(set(all_trip_orders)))

    async def test_different_vehicles_use_their_own_home_depots(self):
        jobs = [
            make_job("order-a", weight=8, volume=2),
            make_job("order-b", WAREHOUSE_TWO, weight=4, volume=2),
        ]
        vehicles = [
            make_vehicle(
                "vehicle-a",
                "driver-a",
                WAREHOUSE_ONE,
                weight_capacity=10,
                volume_capacity=10,
            ),
            make_vehicle(
                "vehicle-b",
                "driver-b",
                WAREHOUSE_TWO,
                weight_capacity=5,
                volume_capacity=10,
            ),
        ]
        prepared = make_prepared(jobs, vehicles)

        with mocked_optimization_engines() as calls:
            result = await self.call_global_preview(prepared)

        self.assertEqual(len(result["trips"]), 2)
        trips_by_vehicle = {
            trip["vehicle_id"]: trip for trip in result["trips"]
        }
        self.assertEqual(
            trips_by_vehicle["vehicle-a"]["home_warehouse_id"],
            WAREHOUSE_ONE,
        )
        self.assertEqual(
            trips_by_vehicle["vehicle-b"]["home_warehouse_id"],
            WAREHOUSE_TWO,
        )
        self.assertEqual(calls["coordinates"][0][0], (-122.0, 47.0))
        self.assertEqual(calls["coordinates"][1][0], (-123.0, 48.0))

    async def test_pipeline_failure_is_reported_without_reclassifying_orders(self):
        jobs = [make_job("order-a")]
        prepared = make_prepared(jobs)
        with (
            patch(
                "app.services.global_trip_optimization.prepare_global_routing_inputs",
                new=AsyncMock(return_value=prepared),
            ),
            patch(
                "app.services.global_trip_optimization.preview_route_optimization",
                new=AsyncMock(side_effect=RuntimeError("matrix unavailable")),
            ),
        ):
            result = await preview_global_trip_optimization()

        trip = result["trips"][0]
        self.assertEqual(trip["optimization_status"], "failed")
        self.assertEqual(set(trip["optimizer_status"].values()), {"not_run"})
        self.assertEqual(trip["errors"][0]["stage"], "trip_optimization_pipeline")
        self.assertEqual(result["unassigned_orders"], [])
        self.assertEqual(result["order_coverage"]["optimization_failed_order_ids"],
                         ["order-a"])
        self.assertEqual(result["order_coverage"]["exact_once"], True)

    async def test_engine_failure_is_partial_and_keeps_per_engine_status(self):
        jobs = [make_job("order-a")]
        prepared = make_prepared(jobs)
        with mocked_optimization_engines(
            hybrid_error=RuntimeError("hybrid failed"),
        ):
            result = await self.call_global_preview(prepared)

        trip = result["trips"][0]
        self.assertEqual(trip["optimization_status"], "partial")
        self.assertEqual(trip["optimizer_status"], {
            "ortools_distance_only": "completed",
            "ortools_hybrid": "failed",
            "vroom": "completed",
        })
        self.assertEqual(
            result["order_coverage"]["partially_optimized_order_ids"],
            ["order-a"],
        )

    async def test_wrong_ortools_driver_identity_fails_that_engine(self):
        prepared = make_prepared([make_job("order-a")])
        with mocked_optimization_engines(
            ortools_driver_override="wrong-driver",
        ):
            result = await self.call_global_preview(prepared)

        trip = result["trips"][0]
        self.assertEqual(trip["optimization_status"], "partial")
        self.assertEqual(
            trip["optimizer_status"],
            {
                "ortools_distance_only": "failed",
                "ortools_hybrid": "failed",
                "vroom": "completed",
            },
        )
        self.assertEqual(
            result["order_coverage"]["partially_optimized_order_ids"],
            ["order-a"],
        )

    async def test_rejected_orders_are_separate_and_global_accounting_is_exact(self):
        jobs = [make_job("order-a")]
        rejected = [{
            "order_id": "rejected-order",
            "warehouse_id": WAREHOUSE_TWO,
            "reason": "invalid_delivery_coordinates",
        }]
        prepared = make_prepared(jobs, rejected=rejected)
        with mocked_optimization_engines():
            result = await self.call_global_preview(prepared)

        self.assertEqual(
            result["rejected_orders"][0]["order_id"],
            "rejected-order",
        )
        self.assertEqual(
            result["order_coverage"]["optimized_order_ids"],
            ["order-a"],
        )
        self.assertEqual(
            result["order_coverage"]["rejected_order_ids"],
            ["rejected-order"],
        )
        self.assertEqual(result["order_coverage"]["pending_order_count"], 2)
        self.assertEqual(result["order_coverage"]["exact_once"], True)

    async def test_duplicate_and_missing_prepared_orders_fail_before_optimization(self):
        duplicate_prepared = make_prepared([make_job("order-a")])
        duplicate_prepared["jobs"].append(
            dict(duplicate_prepared["jobs"][0])
        )
        missing_prepared = make_prepared([
            make_job("order-a"),
            make_job("order-b"),
        ])
        missing_prepared["jobs"] = missing_prepared["jobs"][:1]
        cases = [
            (
                duplicate_prepared,
                "Duplicate Prepared order ID",
            ),
            (missing_prepared, "order accounting mismatch"),
        ]

        for source, expected_message in cases:
            with self.subTest(expected_message=expected_message):
                with (
                    patch(
                        "app.services.global_trip_optimization.prepare_global_routing_inputs",
                        new=AsyncMock(return_value=source),
                    ),
                    patch(
                        "app.services.global_trip_optimization.preview_route_optimization",
                        new=AsyncMock(),
                    ) as optimizer,
                ):
                    with self.assertRaisesRegex(ValueError, expected_message):
                        await preview_global_trip_optimization()
                optimizer.assert_not_awaited()

    async def test_inconsistent_trip_capacity_is_rejected_before_optimization(self):
        source = make_prepared([make_job("order-a")])
        from app.services.global_trip_planning import plan_global_trips

        invalid_plan = plan_global_trips(source)
        invalid_plan["trips"][0]["total_weight_grams"] += 1
        with (
            patch(
                "app.services.global_trip_optimization.prepare_global_routing_inputs",
                new=AsyncMock(return_value=source),
            ),
            patch(
                "app.services.global_trip_optimization.plan_global_trips",
                return_value=invalid_plan,
            ),
            patch(
                "app.services.global_trip_optimization.preview_route_optimization",
                new=AsyncMock(),
            ) as optimizer,
        ):
            with self.assertRaisesRegex(ValueError, "load or capacity data"):
                await preview_global_trip_optimization()
        optimizer.assert_not_awaited()

    async def test_overloaded_trip_is_rejected_before_optimization(self):
        source = make_prepared([
            make_job("order-a", weight=2, volume=1),
        ], [make_vehicle(
            "vehicle-1",
            "driver-1",
            weight_capacity=2,
            volume_capacity=10,
        )])
        from app.services.global_trip_planning import plan_global_trips

        invalid_plan = plan_global_trips(source)
        source["vehicles"][0]["capacity_weight_grams"] = 1
        invalid_plan["trips"][0]["capacity_weight_grams"] = 1
        with (
            patch(
                "app.services.global_trip_optimization.prepare_global_routing_inputs",
                new=AsyncMock(return_value=source),
            ),
            patch(
                "app.services.global_trip_optimization.plan_global_trips",
                return_value=invalid_plan,
            ),
            patch(
                "app.services.global_trip_optimization.preview_route_optimization",
                new=AsyncMock(),
            ) as optimizer,
        ):
            with self.assertRaisesRegex(ValueError, "exceeds vehicle capacity"):
                await preview_global_trip_optimization()
        optimizer.assert_not_awaited()

    async def test_global_api_requires_no_warehouse_and_preserves_old_routes(self):
        with self.assertRaises(ValidationError):
            GlobalRoutingPreviewRequest(warehouse_id=WAREHOUSE_ONE)

        route_paths = {route.path for route in router.routes}
        self.assertIn("/api/v1/routing/global/optimize-preview", route_paths)
        self.assertIn("/api/v1/routing/optimize-preview", route_paths)
        self.assertIn("/api/v1/routing/optimize-preview/batches", route_paths)

        expected = {"status": "global_optimization_preview_ready"}
        with patch(
            "app.api.routing.preview_global_trip_optimization",
            new=AsyncMock(return_value=expected),
        ) as service:
            response = await optimize_global_routing_preview(
                GlobalRoutingPreviewRequest()
            )

        self.assertEqual(response, expected)
        service.assert_awaited_once_with()


if __name__ == "__main__":
    unittest.main()
