import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

from app.api.routing import optimize_warehouse_trip_preview
from app.schemas.routing import (
    WarehouseTripRoutingPreviewRequest,
    WarehouseTripRoutingPreviewResponse,
)
from app.services.warehouse_trip_optimization import (
    preview_warehouse_trip_optimization,
)


WAREHOUSE_ID = UUID("00000000-0000-0000-0000-000000000001")
WAREHOUSE_LOCATION = {"latitude": 47.0, "longitude": -122.0}


def make_prepared(jobs, vehicles):
    warehouse_id = str(WAREHOUSE_ID)
    pending_orders = []
    for job in jobs:
        pending_orders.append({
            "order_id": job["order_id"],
            "warehouse_id": warehouse_id,
            "latitude": job["location"][1],
            "longitude": job["location"][0],
            "weight_kg": job["weight_grams"] / 1000,
            "volume_m3": job["volume_cm3"] / 1_000_000,
            "preparation_status": "prepared",
        })

    warehouse = {
        "id": warehouse_id,
        "code": "WH-1",
        "name": "Selected warehouse",
        "is_active": True,
        "latitude": WAREHOUSE_LOCATION["latitude"],
        "longitude": WAREHOUSE_LOCATION["longitude"],
        "coordinates_valid": True,
    }
    return {
        "status": "warehouse_preparation_complete",
        "warehouses": [warehouse],
        "pending_orders": pending_orders,
        "inactive_warehouse_orders": [],
        "jobs": [dict(job, warehouse_id=warehouse_id) for job in jobs],
        "eligible_drivers": [
            {
                "driver_id": vehicle["driver_id"],
                "vehicle_id": vehicle["vehicle_id"],
                "home_warehouse_id": warehouse_id,
            }
            for vehicle in vehicles
        ],
        "vehicles": [
            {
                **vehicle,
                "home_warehouse_id": warehouse_id,
                "home_warehouse_location": dict(WAREHOUSE_LOCATION),
            }
            for vehicle in vehicles
        ],
        "rejected_orders": [],
        "counts": {
            "pending_orders": len(pending_orders),
            "prepared_orders": len(jobs),
            "rejected_orders": 0,
            "eligible_drivers": len(vehicles),
            "eligible_vehicles": len(vehicles),
        },
    }


def make_job(order_id, weight=1, volume=1):
    return {
        "order_id": order_id,
        "location": [-122.1, 47.1],
        "weight_grams": weight,
        "volume_cm3": volume,
    }


def make_vehicle(vehicle_id, capacity_weight=30, capacity_volume=30):
    return {
        "vehicle_id": vehicle_id,
        "driver_id": f"driver-{vehicle_id}",
        "capacity_weight_grams": capacity_weight,
        "capacity_volume_cm3": capacity_volume,
    }


def optimizer_result(prepared_inputs):
    jobs = prepared_inputs["jobs"]
    vehicle = prepared_inputs["vehicles"][0]
    home = prepared_inputs["warehouse_location"]
    ordered_jobs = list(reversed(jobs))
    weight = sum(job["weight_grams"] for job in jobs)
    volume = sum(job["volume_cm3"] for job in jobs)

    def route_stops(include_order_coordinates, depot_endpoints=False):
        start = {
            "type": "warehouse",
            "latitude": home["latitude"],
            "longitude": home["longitude"],
        }
        end = dict(start)
        if depot_endpoints:
            start["depot_endpoint"] = "start"
            end["depot_endpoint"] = "end"
        stops = [start]
        for job in ordered_jobs:
            stop = {"type": "order", "order_id": job["order_id"]}
            if include_order_coordinates:
                stop["latitude"] = job["location"][1]
                stop["longitude"] = job["location"][0]
            stops.append(stop)
        stops.append(end)
        return stops

    def route(stops):
        return {
            "vehicle_id": vehicle["vehicle_id"],
            "driver_id": vehicle["driver_id"],
            "stops": stops,
            "distance_metres": 500.0,
            "duration_seconds": 60.0,
            "assigned_weight_grams": weight,
            "assigned_volume_cm3": volume,
            "weight_capacity_grams": vehicle["capacity_weight_grams"],
            "volume_capacity_cm3": vehicle["capacity_volume_cm3"],
            "weight_utilization_percent": (
                weight / vehicle["capacity_weight_grams"] * 100
            ),
            "volume_utilization_percent": (
                volume / vehicle["capacity_volume_cm3"] * 100
            ),
        }

    return {
        "status": "optimization_preview_ready",
        "algorithm_errors": {},
        "ortools_routes": [route(route_stops(True))],
        "vroom_routes": [route(route_stops(False, depot_endpoints=True))],
        "vroom_unassigned_orders": [],
        "hybrid_distance_metres": 500.0,
        "hybrid_duration_seconds": 60.0,
        "hybrid_runtime_seconds": 0.01,
        "vroom_distance_metres": 500.0,
        "vroom_duration_seconds": 60.0,
        "vroom_runtime_seconds": 0.01,
        "ortools_distance_only_metres": 450.0,
        "ortools_distance_only_duration_seconds": 55.0,
        "ortools_distance_only_runtime_seconds": 0.01,
    }


class WarehouseTripOptimizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_endpoint_forwards_the_selected_warehouse_id(self):
        expected = {"warehouse_id": str(WAREHOUSE_ID)}
        with patch(
            "app.api.routing.preview_warehouse_trip_optimization",
            new=AsyncMock(return_value=expected),
        ) as preview:
            result = await optimize_warehouse_trip_preview(
                WarehouseTripRoutingPreviewRequest(
                    warehouse_id=WAREHOUSE_ID,
                )
            )

        preview.assert_awaited_once_with(WAREHOUSE_ID)
        self.assertEqual(result, expected)

    async def run_preview(self, prepared):
        calls = []

        async def optimize(**kwargs):
            calls.append(kwargs)
            return optimizer_result(kwargs["prepared_inputs"])

        with (
            patch(
                "app.services.warehouse_trip_optimization.prepare_warehouse_trip_inputs",
                new=AsyncMock(return_value=prepared),
            ) as prepare,
            patch(
                "app.services.global_trip_optimization.preview_route_optimization",
                new=AsyncMock(side_effect=optimize),
            ),
        ):
            result = await preview_warehouse_trip_optimization(WAREHOUSE_ID)

        prepare.assert_awaited_once_with(WAREHOUSE_ID)
        return result, calls

    async def test_125_orders_use_repeatable_trips_across_multiple_vehicles(self):
        jobs = [
            make_job(f"order-{index:03d}")
            for index in range(125)
        ]
        vehicles = [
            make_vehicle(f"vehicle-{index}", 30, 30)
            for index in range(3)
        ]

        result, calls = await self.run_preview(make_prepared(jobs, vehicles))
        WarehouseTripRoutingPreviewResponse.model_validate(result)

        trips = result["trips"]
        self.assertEqual(len(trips), 5)
        self.assertEqual(len(calls), len(trips))
        self.assertTrue(any(
            sum(trip["vehicle_id"] == vehicle_id for trip in trips) > 1
            for vehicle_id in {trip["vehicle_id"] for trip in trips}
        ))
        self.assertEqual(result["counts"]["pending_orders"], 125)
        self.assertEqual(result["counts"]["prepared_orders"], 125)
        self.assertEqual(result["counts"]["assigned_orders"], 125)

        trip_orders = []
        sequences_by_vehicle = {}
        for trip in trips:
            trip_orders.extend(trip["order_ids"])
            sequences_by_vehicle.setdefault(trip["vehicle_id"], []).append(
                trip["trip_sequence"]
            )
            self.assertLessEqual(len(trip["order_ids"]), 30)
            self.assertLessEqual(
                trip["total_weight_grams"],
                trip["capacity_weight_grams"],
            )
            self.assertLessEqual(
                trip["total_volume_cm3"],
                trip["capacity_volume_cm3"],
            )
            self.assertEqual(trip["home_warehouse_id"], str(WAREHOUSE_ID))
            for endpoint in ("start", "end"):
                self.assertEqual(
                    trip[endpoint]["warehouse_id"],
                    str(WAREHOUSE_ID),
                )
                self.assertEqual(
                    trip[endpoint]["location"],
                    WAREHOUSE_LOCATION,
                )

            expected_route_order = list(reversed(trip["order_ids"]))
            optimized = trip["optimization_result"]
            for key in ("ortools_routes", "vroom_routes"):
                stops = optimized[key][0]["stops"]
                self.assertEqual(
                    [
                        stop["order_id"]
                        for stop in stops
                        if stop["type"] == "order"
                    ],
                    expected_route_order,
                )
                self.assertEqual(stops[0]["latitude"], 47.0)
                self.assertEqual(stops[-1]["longitude"], -122.0)

        self.assertCountEqual(
            trip_orders,
            [job["order_id"] for job in jobs],
        )
        self.assertEqual(len(trip_orders), len(set(trip_orders)))
        for sequences in sequences_by_vehicle.values():
            self.assertEqual(sequences, list(range(1, len(sequences) + 1)))

    async def test_weight_and_volume_constraints_are_independent(self):
        for jobs in (
            [make_job("weight-a", 6, 1), make_job("weight-b", 6, 1)],
            [make_job("volume-a", 1, 6), make_job("volume-b", 1, 6)],
        ):
            with self.subTest(order_ids=[job["order_id"] for job in jobs]):
                result, _ = await self.run_preview(make_prepared(
                    jobs,
                    [make_vehicle("vehicle-1", 10, 10)],
                ))
                self.assertEqual(len(result["trips"]), 2)
                for trip in result["trips"]:
                    self.assertLessEqual(
                        trip["total_weight_grams"],
                        trip["capacity_weight_grams"],
                    )
                    self.assertLessEqual(
                        trip["total_volume_cm3"],
                        trip["capacity_volume_cm3"],
                    )
                self.assertEqual(
                    result["order_coverage"]["exact_once"],
                    True,
                )

    async def test_orders_that_fit_no_vehicle_remain_unassigned(self):
        jobs = [make_job("too-large", 11, 1)]
        prepared = make_prepared(
            jobs,
            [make_vehicle("vehicle-1", 10, 10)],
        )

        result, calls = await self.run_preview(prepared)

        self.assertEqual(result["trips"], [])
        self.assertEqual(calls, [])
        self.assertEqual(
            [item["order_id"] for item in result["unassigned_orders"]],
            ["too-large"],
        )
        self.assertTrue(result["unassigned_orders"][0]["reason"])
        self.assertEqual(result["order_coverage"]["exact_once"], True)
        self.assertEqual(result["order_coverage"]["accounted_order_count"], 1)

    async def test_failed_optimization_keeps_planned_order_accounted(self):
        prepared = make_prepared(
            [make_job("order-failed")],
            [make_vehicle("vehicle-1", 10, 10)],
        )
        optimizer = AsyncMock(side_effect=RuntimeError("matrix unavailable"))

        with (
            patch(
                "app.services.warehouse_trip_optimization.prepare_warehouse_trip_inputs",
                new=AsyncMock(return_value=prepared),
            ),
            patch(
                "app.services.global_trip_optimization.preview_route_optimization",
                new=optimizer,
            ),
        ):
            result = await preview_warehouse_trip_optimization(WAREHOUSE_ID)

        self.assertEqual(
            result["order_coverage"]["optimization_failed_order_ids"],
            ["order-failed"],
        )
        self.assertEqual(result["unassigned_orders"], [])
        self.assertEqual(result["rejected_orders"], [])
        self.assertEqual(result["order_coverage"]["exact_once"], True)
