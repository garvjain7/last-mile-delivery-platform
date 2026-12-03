from contextlib import ExitStack, contextmanager
import unittest
from unittest.mock import patch
from uuid import UUID

from app.services import batch_assignment
from app.services.batch_assignment import (
    BatchDefinition,
    plan_batch_assignments,
)


WAREHOUSE_ID = UUID("00000000-0000-0000-0000-000000000001")


class FakeTransaction:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        self.session.transaction_active = True
        self.session.transaction_count += 1
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self.session.transaction_active = False
        return False


class FakeSession:
    def __init__(self):
        self.statements = []
        self.transaction_active = False
        self.transaction_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    def begin(self):
        return FakeTransaction(self)

    async def execute(self, statement):
        self.statements.append(str(statement))


def vehicle(vehicle_id, driver_id, weight_capacity, volume_capacity):
    return {
        "vehicle_id": vehicle_id,
        "driver_id": driver_id,
        "capacity_weight_grams": weight_capacity,
        "capacity_volume_cm3": volume_capacity,
    }


def prepared_batch(
    batch,
    weight=100,
    volume=100,
    vehicles=None,
    rejected=0,
):
    jobs = [
        {
            "order_id": f"order-{batch.offset + index}",
            "weight_grams": weight,
            "volume_cm3": volume,
        }
        for index in range(batch.max_orders - rejected)
    ]
    return {
        "status": "ready_for_payload_build",
        "orders_considered": batch.max_orders,
        "jobs": jobs,
        "orders_rejected": [
            {"order_id": f"rejected-{batch.batch_number}-{index}"}
            for index in range(rejected)
        ],
        "vehicles": vehicles or [],
    }


def definitions(count, batch_size=1):
    return [
        BatchDefinition(
            batch_number=index + 1,
            offset=index * batch_size,
            max_orders=batch_size,
        )
        for index in range(count)
    ]


class BatchAssignmentTests(unittest.IsolatedAsyncioTestCase):
    def mock_preparation(self, batches, response_factory):
        by_offset = {batch.offset: batch for batch in batches}
        session = FakeSession()

        async def prepare(**kwargs):
            batch = by_offset[kwargs["offset"]]
            self.assertEqual(kwargs["warehouse_id"], WAREHOUSE_ID)
            self.assertEqual(kwargs["max_orders"], batch.max_orders)
            self.assertIs(kwargs["session"], session)
            self.assertTrue(session.transaction_active)
            self.assertEqual(len(session.statements), 1)
            return response_factory(batch)

        @contextmanager
        def patched_preparation():
            with ExitStack() as stack:
                stack.enter_context(patch(
                    "app.services.batch_assignment.prepare_routing_inputs",
                    new=prepare,
                ))
                stack.enter_context(patch(
                    "app.services.batch_assignment.AsyncSessionLocal",
                    return_value=session,
                ))
                yield session

        return patched_preparation()

    async def test_all_batches_share_read_only_repeatable_read_transaction(self):
        batches = definitions(3, batch_size=2)
        vehicles = [
            vehicle("vehicle-1", "driver-1", 1000, 1000),
            vehicle("vehicle-2", "driver-2", 1000, 1000),
            vehicle("vehicle-3", "driver-3", 1000, 1000),
        ]

        with self.mock_preparation(
            batches, lambda batch: prepared_batch(batch, vehicles=vehicles)
        ) as session:
            original_matching = batch_assignment._minimum_cost_maximum_matching

            def verify_transaction_closed(*args, **kwargs):
                self.assertFalse(session.transaction_active)
                return original_matching(*args, **kwargs)

            with patch(
                "app.services.batch_assignment._minimum_cost_maximum_matching",
                side_effect=verify_transaction_closed,
            ):
                results = await plan_batch_assignments(WAREHOUSE_ID, batches)

        self.assertEqual(
            session.statements,
            [
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            ],
        )
        self.assertEqual(session.transaction_count, 1)
        self.assertFalse(session.transaction_active)
        self.assertEqual(
            [item["offset"] for item in results],
            [batch.offset for batch in batches],
        )
        self.assertEqual(
            [item["requested_order_count"] for item in results],
            [batch.max_orders for batch in batches],
        )
        selected_vehicle_ids = [
            item["selected_vehicle_id"] for item in results
        ]
        self.assertEqual(len(set(selected_vehicle_ids)), len(batches))

    async def test_five_batches_get_five_distinct_suitable_vehicles(self):
        batches = definitions(5)
        vehicles = [
            vehicle(f"vehicle-{index}", f"driver-{index}", 1000, 1000)
            for index in range(5)
        ]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(batch, vehicles=vehicles)
        ):
            results = await plan_batch_assignments(WAREHOUSE_ID, batches)

        self.assertEqual([item["status"] for item in results], ["assigned"] * 5)
        assigned_ids = [item["selected_vehicle_id"] for item in results]
        self.assertEqual(len(set(assigned_ids)), 5)
        self.assertTrue(all(item["selected_driver_id"] for item in results))

    async def test_more_batches_than_vehicles_leaves_some_unassignable(self):
        batches = definitions(5)
        vehicles = [
            vehicle(f"vehicle-{index}", f"driver-{index}", 1000, 1000)
            for index in range(3)
        ]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(batch, vehicles=vehicles)
        ):
            results = await plan_batch_assignments(WAREHOUSE_ID, batches)

        self.assertEqual(sum(item["status"] == "assigned" for item in results), 3)
        self.assertEqual(sum(item["status"] == "unassignable" for item in results), 2)
        assigned_ids = [
            item["selected_vehicle_id"]
            for item in results
            if item["status"] == "assigned"
        ]
        self.assertEqual(len(set(assigned_ids)), len(assigned_ids))

    async def test_best_capacity_fit_avoids_using_a_larger_vehicle(self):
        batches = definitions(1)
        vehicles = [
            vehicle("vehicle-large", "driver-large", 1000, 1000),
            vehicle("vehicle-small", "driver-small", 200, 200),
        ]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(
                batch, weight=100, volume=100, vehicles=vehicles
            )
        ):
            result = (await plan_batch_assignments(WAREHOUSE_ID, batches))[0]

        self.assertEqual(result["selected_vehicle_id"], "vehicle-small")
        self.assertEqual(result["weight_utilization_percent"], 50)
        self.assertEqual(result["volume_utilization_percent"], 50)

    async def test_weight_over_capacity_is_unassignable(self):
        batches = definitions(1)
        vehicles = [vehicle("vehicle-1", "driver-1", 99, 1000)]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(
                batch, weight=100, volume=10, vehicles=vehicles
            )
        ):
            result = (await plan_batch_assignments(WAREHOUSE_ID, batches))[0]

        self.assertEqual(result["status"], "unassignable")
        self.assertIn("weight and volume capacities", result["reason"])
        self.assertIsNone(result["selected_vehicle_id"])

    async def test_volume_over_capacity_is_unassignable(self):
        batches = definitions(1)
        vehicles = [vehicle("vehicle-1", "driver-1", 1000, 99)]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(
                batch, weight=10, volume=100, vehicles=vehicles
            )
        ):
            result = (await plan_batch_assignments(WAREHOUSE_ID, batches))[0]

        self.assertEqual(result["status"], "unassignable")
        self.assertIn("weight and volume capacities", result["reason"])

    async def test_duplicate_driver_rows_are_one_physical_vehicle(self):
        batches = definitions(2)
        rows = [
            vehicle("vehicle-1", "driver-z", 1000, 1000),
            vehicle("vehicle-1", "driver-a", 1000, 1000),
        ]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(batch, vehicles=rows)
        ):
            results = await plan_batch_assignments(WAREHOUSE_ID, batches)

        assigned = [item for item in results if item["status"] == "assigned"]
        self.assertEqual(len(assigned), 1)
        self.assertEqual(assigned[0]["selected_vehicle_id"], "vehicle-1")
        self.assertEqual(assigned[0]["selected_driver_id"], "driver-a")

    async def test_batch_with_rejected_orders_is_not_partially_assigned(self):
        batches = definitions(1, batch_size=2)
        vehicles = [vehicle("vehicle-1", "driver-1", 1000, 1000)]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(
                batch, vehicles=vehicles, rejected=1
            )
        ):
            result = (await plan_batch_assignments(WAREHOUSE_ID, batches))[0]

        self.assertEqual(result["status"], "unassignable")
        self.assertEqual(result["prepared_order_count"], 1)
        self.assertEqual(result["rejected_order_count"], 1)
        self.assertIsNone(result["batch_total_weight_grams"])
        self.assertIsNone(result["selected_vehicle_id"])

    async def test_vehicle_that_fits_small_batch_is_preserved_for_larger_batch(self):
        batches = definitions(2)
        small_vehicle = vehicle("vehicle-small", "driver-small", 10, 10)
        large_vehicle = vehicle("vehicle-large", "driver-large", 20, 20)

        def responses(batch):
            if batch.batch_number == 1:
                return prepared_batch(
                    batch, weight=8, volume=8,
                    vehicles=[small_vehicle, large_vehicle],
                )
            return prepared_batch(
                batch, weight=15, volume=15,
                vehicles=[small_vehicle, large_vehicle],
            )

        with self.mock_preparation(batches, responses):
            results = await plan_batch_assignments(WAREHOUSE_ID, batches)

        self.assertEqual(
            [item["selected_vehicle_id"] for item in results],
            ["vehicle-small", "vehicle-large"],
        )

    async def test_matching_reroutes_earlier_assignment_for_constrained_batch(self):
        batches = definitions(2)
        vehicle_a = vehicle("vehicle-a", "driver-a", 200, 100)
        vehicle_b = vehicle("vehicle-b", "driver-b", 150, 150)

        def responses(batch):
            if batch.batch_number == 1:
                return prepared_batch(
                    batch, weight=100, volume=100,
                    vehicles=[vehicle_a, vehicle_b],
                )
            return prepared_batch(
                batch, weight=175, volume=100,
                vehicles=[vehicle_a, vehicle_b],
            )

        with self.mock_preparation(batches, responses):
            results = await plan_batch_assignments(WAREHOUSE_ID, batches)

        self.assertEqual(
            [item["selected_vehicle_id"] for item in results],
            ["vehicle-b", "vehicle-a"],
        )
        self.assertEqual([item["status"] for item in results], ["assigned"] * 2)

    async def test_incomplete_batch_without_rejection_entries_is_unassignable(self):
        batches = definitions(1, batch_size=25)
        vehicles = [vehicle("vehicle-1", "driver-1", 10000, 10000)]

        def response_with_one_order_missing(batch):
            response = prepared_batch(batch, vehicles=vehicles)
            response["orders_considered"] = 24
            response["jobs"] = response["jobs"][:24]
            return response

        with self.mock_preparation(batches, response_with_one_order_missing):
            result = (await plan_batch_assignments(WAREHOUSE_ID, batches))[0]

        self.assertEqual(result["status"], "unassignable")
        self.assertEqual(result["prepared_order_count"], 24)
        self.assertEqual(result["rejected_order_count"], 0)
        self.assertIsNone(result["selected_vehicle_id"])
        self.assertIsNone(result["selected_driver_id"])

    async def test_assignment_is_deterministic_across_repeated_runs(self):
        batches = definitions(3)
        vehicles = [
            vehicle("vehicle-c", "driver-c", 1000, 1000),
            vehicle("vehicle-a", "driver-a", 1000, 1000),
            vehicle("vehicle-b", "driver-b", 1000, 1000),
        ]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(batch, vehicles=vehicles)
        ):
            first = await plan_batch_assignments(WAREHOUSE_ID, batches)
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(batch, vehicles=vehicles)
        ):
            second = await plan_batch_assignments(WAREHOUSE_ID, batches)

        self.assertEqual(first, second)
        self.assertEqual(
            [item["selected_vehicle_id"] for item in first],
            ["vehicle-a", "vehicle-b", "vehicle-c"],
        )

    async def test_physical_vehicle_is_never_assigned_to_two_batches(self):
        batches = definitions(4)
        vehicles = [
            vehicle("vehicle-1", "driver-1", 1000, 1000),
            vehicle("vehicle-2", "driver-2", 1000, 1000),
        ]
        with self.mock_preparation(
            batches, lambda batch: prepared_batch(batch, vehicles=vehicles)
        ):
            results = await plan_batch_assignments(WAREHOUSE_ID, batches)

        assigned_ids = [
            item["selected_vehicle_id"]
            for item in results
            if item["status"] == "assigned"
        ]
        self.assertEqual(len(assigned_ids), 2)
        self.assertEqual(len(set(assigned_ids)), len(assigned_ids))


if __name__ == "__main__":
    unittest.main()
