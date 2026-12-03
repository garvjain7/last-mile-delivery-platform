import copy
import unittest

from app.services.global_trip_planning import plan_global_trips


WAREHOUSE_ONE = "warehouse-1"
WAREHOUSE_TWO = "warehouse-2"


def warehouse(warehouse_id, latitude=47.0, longitude=-122.0):
    return {
        "id": warehouse_id,
        "code": warehouse_id.upper(),
        "name": warehouse_id,
        "is_active": True,
        "latitude": latitude,
        "longitude": longitude,
        "coordinates_valid": True,
    }


def order(order_id, warehouse_id=WAREHOUSE_ONE, weight=1, volume=1):
    return {
        "order_id": order_id,
        "warehouse_id": warehouse_id,
        "latitude": 47.1,
        "longitude": -122.1,
        "weight_kg": weight / 1000,
        "volume_m3": volume / 1_000_000,
        "preparation_status": "prepared",
    }


def job(order_id, warehouse_id=WAREHOUSE_ONE, weight=1, volume=1):
    return {
        "order_id": order_id,
        "warehouse_id": warehouse_id,
        "location": [-122.1, 47.1],
        "weight_grams": weight,
        "volume_cm3": volume,
    }


def vehicle(
    vehicle_id="vehicle-1",
    home_warehouse_id=WAREHOUSE_ONE,
    weight_capacity=10,
    volume_capacity=10,
):
    home = {
        WAREHOUSE_ONE: {"latitude": 47.0, "longitude": -122.0},
        WAREHOUSE_TWO: {"latitude": 48.0, "longitude": -123.0},
    }[home_warehouse_id]
    return {
        "vehicle_id": vehicle_id,
        "driver_id": "untrusted-representative-driver",
        "home_warehouse_id": home_warehouse_id,
        "home_warehouse_location": home,
        "capacity_weight_grams": weight_capacity,
        "capacity_volume_cm3": volume_capacity,
    }


def driver(driver_id="driver-1", vehicle_id="vehicle-1", home=WAREHOUSE_ONE):
    return {
        "driver_id": driver_id,
        "vehicle_id": vehicle_id,
        "home_warehouse_id": home,
    }


def prepared(
    orders,
    jobs,
    vehicles=None,
    drivers=None,
    rejected=None,
    warehouses=None,
):
    rejected = rejected or []
    pending_orders = copy.deepcopy(orders)
    rejected_by_id = {item["order_id"]: item for item in rejected}
    for pending_order in pending_orders:
        rejected_item = rejected_by_id.get(pending_order["order_id"])
        if rejected_item:
            pending_order["preparation_status"] = "rejected"
            pending_order["reason"] = rejected_item["reason"]
    return {
        "status": "global_preparation_complete",
        "warehouses": warehouses or [
            warehouse(WAREHOUSE_ONE),
            warehouse(WAREHOUSE_TWO, latitude=48.0, longitude=-123.0),
        ],
        "pending_orders": pending_orders,
        "jobs": copy.deepcopy(jobs),
        "eligible_drivers": drivers if drivers is not None else [driver()],
        "vehicles": vehicles if vehicles is not None else [vehicle()],
        "rejected_orders": copy.deepcopy(rejected),
    }


class GlobalTripPlanningTests(unittest.TestCase):
    def test_orders_from_multiple_warehouses_share_one_trip_from_vehicle_home(self):
        source = prepared(
            orders=[
                order("order-a", WAREHOUSE_ONE, 2, 2),
                order("order-b", WAREHOUSE_TWO, 3, 3),
            ],
            jobs=[
                job("order-a", WAREHOUSE_ONE, 2, 2),
                job("order-b", WAREHOUSE_TWO, 3, 3),
            ],
            vehicles=[
                vehicle(
                    home_warehouse_id=WAREHOUSE_TWO,
                    weight_capacity=10,
                    volume_capacity=10,
                )
            ],
            drivers=[driver(home=WAREHOUSE_TWO)],
        )

        plan = plan_global_trips(source)

        self.assertEqual(len(plan["trips"]), 1)
        trip = plan["trips"][0]
        self.assertEqual(set(trip["order_ids"]), {"order-a", "order-b"})
        self.assertEqual(
            set(trip["order_warehouse_ids"]),
            {WAREHOUSE_ONE, WAREHOUSE_TWO},
        )
        self.assertEqual(trip["home_warehouse_id"], WAREHOUSE_TWO)
        self.assertEqual(trip["start"]["warehouse_id"], WAREHOUSE_TWO)
        self.assertEqual(trip["end"]["warehouse_id"], WAREHOUSE_TWO)
        self.assertEqual(
            trip["start"]["location"],
            trip["end"]["location"],
        )
        self.assertEqual(
            trip["start"]["location"],
            {"latitude": 48.0, "longitude": -123.0},
        )

    def test_one_vehicle_gets_sequential_trips_when_weight_and_volume_fill(self):
        source = prepared(
            orders=[
                order("order-a", weight=7, volume=3),
                order("order-b", weight=3, volume=7),
                order("order-c", weight=7, volume=7),
            ],
            jobs=[
                job("order-a", weight=7, volume=3),
                job("order-b", weight=3, volume=7),
                job("order-c", weight=7, volume=7),
            ],
            vehicles=[vehicle(weight_capacity=10, volume_capacity=10)],
        )

        plan = plan_global_trips(source)

        self.assertEqual(len(plan["trips"]), 2)
        self.assertEqual(
            [trip["trip_sequence"] for trip in plan["trips"]],
            [1, 2],
        )
        self.assertEqual(
            {trip["vehicle_id"] for trip in plan["trips"]},
            {"vehicle-1"},
        )
        for trip in plan["trips"]:
            self.assertLessEqual(trip["total_weight_grams"], 10)
            self.assertLessEqual(trip["total_volume_cm3"], 10)
            self.assertLessEqual(trip["weight_utilization_percent"], 100)
            self.assertLessEqual(trip["volume_utilization_percent"], 100)
            self.assertEqual(trip["driver_id"], "driver-1")

    def test_vehicle_trips_never_exceed_thirty_orders(self):
        order_ids = [f"order-{index:02d}" for index in range(31)]
        source = prepared(
            orders=[order(order_id) for order_id in order_ids],
            jobs=[job(order_id) for order_id in order_ids],
            vehicles=[vehicle(weight_capacity=100, volume_capacity=100)],
        )

        plan = plan_global_trips(source)

        self.assertEqual(
            [trip["trip_sequence"] for trip in plan["trips"]],
            [1, 2],
        )
        self.assertEqual(
            [len(trip["order_ids"]) for trip in plan["trips"]],
            [30, 1],
        )
        self.assertEqual(
            {
                order_id
                for trip in plan["trips"]
                for order_id in trip["order_ids"]
            },
            set(order_ids),
        )

    def test_orders_that_exceed_all_vehicles_are_unassigned_with_a_reason(self):
        source = prepared(
            orders=[order("too-heavy", weight=11, volume=2)],
            jobs=[job("too-heavy", weight=11, volume=2)],
        )

        plan = plan_global_trips(source)

        self.assertEqual(plan["trips"], [])
        self.assertEqual(plan["unassigned_orders"][0]["order_id"], "too-heavy")
        self.assertIn("capacity", plan["unassigned_orders"][0]["reason"])
        self.assertEqual(plan["counts"]["pending_orders"], 1)
        self.assertEqual(plan["counts"]["assigned_orders"], 0)

    def test_rejected_orders_are_preserved_and_accounted(self):
        rejected = [{
            "order_id": "invalid-order",
            "warehouse_id": WAREHOUSE_TWO,
            "reason": "invalid_delivery_coordinates",
        }]
        source = prepared(
            orders=[
                order("valid-order"),
                order("invalid-order", WAREHOUSE_TWO),
            ],
            jobs=[job("valid-order")],
            rejected=rejected,
        )

        plan = plan_global_trips(source)

        self.assertEqual(plan["trips"][0]["order_ids"], ["valid-order"])
        self.assertEqual(
            plan["unassigned_orders"],
            [{
                **source["pending_orders"][1],
                "reason": "invalid_delivery_coordinates",
                "status": "rejected",
            }],
        )
        self.assertEqual(plan["counts"]["pending_orders"], 2)
        self.assertEqual(plan["counts"]["rejected_orders"], 1)
        self.assertEqual(plan["counts"]["assigned_orders"], 1)

    def test_no_eligible_vehicles_accounts_for_all_valid_orders(self):
        source = prepared(
            orders=[order("order-a")],
            jobs=[job("order-a")],
            vehicles=[],
            drivers=[],
        )

        plan = plan_global_trips(source)

        self.assertEqual(plan["trips"], [])
        self.assertEqual(plan["unassigned_orders"][0]["order_id"], "order-a")
        self.assertEqual(
            plan["unassigned_orders"][0]["reason"],
            "No eligible vehicles are available.",
        )
        self.assertEqual(plan["counts"]["pending_orders"], 1)

    def test_multiple_eligible_drivers_use_real_driver_records(self):
        source = prepared(
            orders=[
                order("order-a", weight=7, volume=7),
                order("order-b", weight=7, volume=7),
            ],
            jobs=[
                job("order-a", weight=7, volume=7),
                job("order-b", weight=7, volume=7),
            ],
            vehicles=[vehicle(weight_capacity=10, volume_capacity=10)],
            drivers=[
                driver("driver-z"),
                driver("driver-a"),
            ],
        )

        plan = plan_global_trips(source)

        self.assertEqual(len(plan["trips"]), 2)
        self.assertEqual(
            {trip["driver_id"] for trip in plan["trips"]},
            {"driver-a"},
        )
        self.assertTrue(
            all(
                trip["driver_id"] in {"driver-a", "driver-z"}
                for trip in plan["trips"]
            )
        )
        self.assertEqual(
            [trip["trip_sequence"] for trip in plan["trips"]],
            [1, 2],
        )
        self.assertEqual(
            len({trip["trip_id"] for trip in plan["trips"]}),
            len(plan["trips"]),
        )

    def test_duplicate_order_ids_raise_validation_error(self):
        source = prepared(
            orders=[order("order-a")],
            jobs=[job("order-a"), job("order-a")],
        )

        with self.assertRaisesRegex(ValueError, "Duplicate Prepared order ID"):
            plan_global_trips(source)

    def test_missing_order_id_between_preparation_categories_raises_error(self):
        source = prepared(
            orders=[order("order-a"), order("order-b")],
            jobs=[job("order-a")],
        )

        with self.assertRaisesRegex(
            ValueError,
            "order accounting mismatch.*order-b",
        ):
            plan_global_trips(source)

    def test_driver_cannot_reference_a_different_home_than_its_vehicle(self):
        source = prepared(
            orders=[order("order-a")],
            jobs=[job("order-a")],
            drivers=[driver("driver-1", home=WAREHOUSE_TWO)],
        )

        with self.assertRaisesRegex(ValueError, "conflicting home warehouses"):
            plan_global_trips(source)

    def test_repeated_runs_are_deterministic_and_orders_appear_once(self):
        source = prepared(
            orders=[
                order("order-c", WAREHOUSE_TWO, 4, 4),
                order("order-a", WAREHOUSE_ONE, 4, 4),
                order("order-b", WAREHOUSE_TWO, 4, 4),
            ],
            jobs=[
                job("order-c", WAREHOUSE_TWO, 4, 4),
                job("order-a", WAREHOUSE_ONE, 4, 4),
                job("order-b", WAREHOUSE_TWO, 4, 4),
            ],
            vehicles=[
                vehicle("vehicle-2", WAREHOUSE_TWO, 8, 8),
                vehicle("vehicle-1", WAREHOUSE_ONE, 8, 8),
            ],
            drivers=[
                driver("driver-2", "vehicle-2", WAREHOUSE_TWO),
                driver("driver-1", "vehicle-1", WAREHOUSE_ONE),
            ],
        )

        first = plan_global_trips(source)
        second = plan_global_trips(source)

        self.assertEqual(first, second)
        all_order_ids = [
            order_id
            for trip in first["trips"]
            for order_id in trip["order_ids"]
        ] + [
            item["order_id"] for item in first["unassigned_orders"]
        ]
        self.assertCountEqual(
            all_order_ids,
            ["order-a", "order-b", "order-c"],
        )
        self.assertEqual(len(all_order_ids), len(set(all_order_ids)))


if __name__ == "__main__":
    unittest.main()
