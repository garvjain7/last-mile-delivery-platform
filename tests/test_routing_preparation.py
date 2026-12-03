import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from uuid import UUID

from app.api.routing import optimize_routing_batches_preview
from app.schemas.routing import (
    BatchRoutingPreviewRequest,
    RoutingBatchDefinitionRequest,
)
from app.services.routing_preparation import (
    prepare_global_routing_inputs,
    prepare_routing_inputs,
    prepare_warehouse_trip_inputs,
)


WAREHOUSE_ID = UUID("00000000-0000-0000-0000-000000000001")


class FakeMappings:
    def __init__(self, first=None, rows=None):
        self._first = first
        self._rows = rows or []

    def first(self):
        return self._first

    def all(self):
        return self._rows


class FakeResult:
    def __init__(self, first=None, rows=None):
        self._mappings = FakeMappings(first=first, rows=rows)

    def mappings(self):
        return self._mappings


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
    def __init__(self, warehouse, orders=None, vehicles=None):
        self.warehouse = warehouse
        self.orders = orders or []
        self.vehicles = vehicles or []
        self.queries = []
        self.statements = []
        self.parameters = []
        self.exit_count = 0
        self.transaction_active = False
        self.transaction_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self.exit_count += 1
        return False

    def begin(self):
        return FakeTransaction(self)

    async def execute(self, statement, _parameters=None):
        query = str(statement)
        self.statements.append(query)
        self.parameters.append(_parameters)
        if query.startswith("SET TRANSACTION"):
            if not self.transaction_active:
                raise AssertionError("Transaction settings must be set in a transaction.")
            return FakeResult()
        if "FROM public.warehouses" in query:
            self.queries.append("warehouse")
            return FakeResult(first=self.warehouse)
        if "FROM public.orders" in query:
            self.queries.append("orders")
            warehouse_id = (_parameters or {}).get("warehouse_id")
            rows = [
                order for order in self.orders
                if "warehouse_id" not in order
                or str(order["warehouse_id"]) == str(warehouse_id)
            ]
            return FakeResult(rows=rows)
        if "FROM public.drivers AS d" in query:
            self.queries.append("vehicles")
            warehouse_id = (_parameters or {}).get("warehouse_id")
            rows = [
                vehicle for vehicle in self.vehicles
                if "home_warehouse_id" not in vehicle
                or str(vehicle["home_warehouse_id"]) == str(warehouse_id)
            ]
            return FakeResult(rows=rows)
        raise AssertionError(f"Unexpected query: {query}")


class GlobalFakeSession:
    def __init__(self, warehouses=None, orders=None, drivers=None):
        self.warehouses = warehouses or []
        self.orders = orders or []
        self.drivers = drivers or []
        self.statements = []
        self.queries = []
        self.transaction_active = False
        self.transaction_count = 0
        self.exit_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self.exit_count += 1
        return False

    def begin(self):
        return FakeTransaction(self)

    async def execute(self, statement, _parameters=None):
        query = str(statement)
        self.statements.append(query)
        if query.startswith("SET TRANSACTION"):
            if not self.transaction_active:
                raise AssertionError("Transaction settings must precede all reads.")
            return FakeResult()
        if not self.transaction_active:
            raise AssertionError("Global preparation reads must share one transaction.")

        if "FROM public.warehouses" in query:
            self.queries.append("warehouses")
            return FakeResult(rows=[
                warehouse for warehouse in self.warehouses
                if warehouse["is_active"]
            ])

        if "FROM public.orders AS o" in query:
            if "w.is_active = FALSE" in query:
                self.queries.append("inactive_orders")
                inactive_warehouse_ids = {
                    str(warehouse["id"])
                    for warehouse in self.warehouses
                    if not warehouse["is_active"]
                }
                rows = [
                    order for order in self.orders
                    if order["status"] == "pending"
                    and str(order["warehouse_id"]) in inactive_warehouse_ids
                ]
                rows.sort(key=lambda order: (
                    order["created_at"],
                    str(order["id"]),
                ))
                return FakeResult(rows=rows)

            self.queries.append("orders")
            active_warehouse_ids = {
                str(warehouse["id"])
                for warehouse in self.warehouses
                if warehouse["is_active"]
            }
            rows = [
                order for order in self.orders
                if order["status"] == "pending"
                and str(order["warehouse_id"]) in active_warehouse_ids
            ]
            rows.sort(key=lambda order: (
                order["created_at"],
                str(order["id"]),
            ))
            return FakeResult(rows=rows)

        if "FROM public.drivers AS d" in query:
            self.queries.append("drivers")
            busy_vehicle_ids = {
                str(driver["vehicle_id"])
                for driver in self.drivers
                if driver["has_active_route"]
            }
            rows = [
                driver for driver in self.drivers
                if driver["driver_status"] == "available"
                and driver["vehicle_is_active"]
                and driver["max_weight_kg"] > 0
                and driver["max_volume_m3"] > 0
                and str(driver["vehicle_id"]) not in busy_vehicle_ids
            ]
            rows.sort(key=lambda driver: (
                str(driver["vehicle_id"]),
                str(driver["driver_id"]),
            ))
            return FakeResult(rows=rows)

        raise AssertionError(f"Unexpected query: {query}")


def global_warehouse(
    warehouse_id,
    *,
    active=True,
    latitude=47.0,
    longitude=-122.0,
):
    return {
        "id": warehouse_id,
        "code": f"WH-{str(warehouse_id)[-1]}",
        "name": f"Warehouse {str(warehouse_id)[-1]}",
        "is_active": active,
        "latitude": latitude,
        "longitude": longitude,
    }


def global_order(order_id, warehouse_id, created_at, **overrides):
    order = {
        "id": order_id,
        "warehouse_id": warehouse_id,
        "warehouse_code": f"WH-{str(warehouse_id)[-1]}",
        "created_at": created_at,
        "latitude": 47.1,
        "longitude": -122.1,
        "weight_kg": 1.25,
        "volume_m3": 0.2,
        "window_earliest": None,
        "window_latest": None,
        "status": "pending",
    }
    order.update(overrides)
    return order


def eligible_driver(
    driver_id,
    vehicle_id,
    home_warehouse_id,
    **overrides,
):
    driver = {
        "driver_id": driver_id,
        "vehicle_id": vehicle_id,
        "home_warehouse_id": home_warehouse_id,
        "vehicle_type": "van",
        "max_weight_kg": 100,
        "max_volume_m3": 10,
        "driver_status": "available",
        "vehicle_is_active": True,
        "has_active_route": False,
    }
    driver.update(overrides)
    return driver


class RoutingPreparationWarehouseTests(unittest.IsolatedAsyncioTestCase):
    async def prepare_with_warehouse(
        self,
        warehouse,
        orders=None,
        vehicles=None,
    ):
        session = FakeSession(warehouse, orders=orders, vehicles=vehicles)
        with patch(
            "app.services.routing_preparation.AsyncSessionLocal",
            return_value=session,
        ):
            result = await prepare_routing_inputs(WAREHOUSE_ID, max_orders=1)
        return result, session

    async def test_active_warehouse_continues_preparation(self):
        result, session = await self.prepare_with_warehouse(
            {
                "id": WAREHOUSE_ID,
                "code": "ACTIVE",
                "name": "Active warehouse",
                "is_active": True,
                "latitude": 47.0,
                "longitude": -122.0,
            },
            orders=[{
                "id": "order-active",
                "latitude": 47.1,
                "longitude": -122.1,
                "weight_kg": 1.5,
                "volume_m3": 0.25,
                "window_earliest": None,
                "window_latest": None,
            }],
            vehicles=[{
                "driver_id": "driver-active",
                "vehicle_id": "vehicle-active",
                "vehicle_type": "van",
                "max_weight_kg": 100,
                "max_volume_m3": 10,
            }],
        )

        self.assertEqual(
            result["status"],
            "ready_for_payload_build",
        )
        self.assertEqual(result["jobs_prepared"], 1)
        self.assertEqual(result["jobs"][0]["order_id"], "order-active")
        self.assertEqual(result["vehicles"][0]["vehicle_id"], "vehicle-active")
        self.assertEqual(session.queries, ["warehouse", "orders", "vehicles"])
        self.assertIn("is_active", session.statements[0])

    async def test_complete_warehouse_preparation_loads_all_selected_orders_read_only(self):
        other_warehouse_id = UUID("00000000-0000-0000-0000-000000000002")
        created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        orders = [
            global_order(f"order-{index:03d}", WAREHOUSE_ID, created_at)
            for index in range(125)
        ]
        orders.append(global_order(
            "other-warehouse-order",
            other_warehouse_id,
            created_at,
        ))
        vehicles = [
            eligible_driver(
                f"driver-{index}",
                f"vehicle-{index}",
                WAREHOUSE_ID,
            )
            for index in range(3)
        ]
        vehicles.append(eligible_driver(
            "other-driver",
            "other-vehicle",
            other_warehouse_id,
        ))
        session = FakeSession({
            "id": WAREHOUSE_ID,
            "code": "ACTIVE",
            "name": "Active warehouse",
            "is_active": True,
            "latitude": 47.0,
            "longitude": -122.0,
        }, orders=orders, vehicles=vehicles)

        with patch(
            "app.services.routing_preparation.AsyncSessionLocal",
            return_value=session,
        ):
            result = await prepare_warehouse_trip_inputs(WAREHOUSE_ID)

        self.assertEqual(session.transaction_count, 1)
        self.assertEqual(session.queries, ["warehouse", "orders", "vehicles"])
        self.assertIn("READ ONLY", session.statements[0])
        order_query = session.statements[2]
        self.assertIn("o.warehouse_id = :warehouse_id", order_query)
        self.assertIn("o.status::text = 'pending'", order_query)
        self.assertNotIn("LIMIT", order_query.upper())
        self.assertNotIn("OFFSET", order_query.upper())
        vehicle_query = session.statements[3]
        self.assertIn("d.home_warehouse_id = :warehouse_id", vehicle_query)
        self.assertIn("route_driver.vehicle_id = v.id", vehicle_query)
        self.assertIn("'planned'", vehicle_query)
        self.assertIn("'in_progress'", vehicle_query)
        self.assertEqual(result["counts"]["pending_orders"], 125)
        self.assertEqual(result["counts"]["prepared_orders"], 125)
        self.assertEqual(
            {order["warehouse_id"] for order in result["pending_orders"]},
            {str(WAREHOUSE_ID)},
        )
        self.assertEqual(
            {vehicle["vehicle_id"] for vehicle in result["vehicles"]},
            {"vehicle-0", "vehicle-1", "vehicle-2"},
        )
        self.assertEqual(len(result["eligible_drivers"]), 3)

    async def test_complete_warehouse_preparation_reports_invalid_pending_orders(self):
        created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        session = FakeSession({
            "id": WAREHOUSE_ID,
            "code": "ACTIVE",
            "name": "Active warehouse",
            "is_active": True,
            "latitude": 47.0,
            "longitude": -122.0,
        }, orders=[
            global_order(
                "valid-order",
                WAREHOUSE_ID,
                created_at,
            ),
            global_order(
                "invalid-order",
                WAREHOUSE_ID,
                created_at,
                latitude=None,
                longitude=None,
            ),
        ])

        with patch(
            "app.services.routing_preparation.AsyncSessionLocal",
            return_value=session,
        ):
            result = await prepare_warehouse_trip_inputs(WAREHOUSE_ID)

        self.assertEqual(result["counts"]["pending_orders"], 2)
        self.assertEqual(result["counts"]["prepared_orders"], 1)
        self.assertEqual(result["counts"]["rejected_orders"], 1)
        self.assertEqual(
            result["rejected_orders"],
            [{
                "order_id": "invalid-order",
                "warehouse_id": str(WAREHOUSE_ID),
                "warehouse_code": "ACTIVE",
                "created_at": created_at,
                "latitude": None,
                "longitude": None,
                "weight_kg": 1.25,
                "volume_m3": 0.2,
                "window_earliest": None,
                "window_latest": None,
                "reason": "invalid_delivery_coordinates",
            }],
        )

    async def test_caller_provided_session_is_reused_without_being_closed(self):
        session = FakeSession({
            "id": WAREHOUSE_ID,
            "code": "ACTIVE",
            "name": "Active warehouse",
            "is_active": True,
            "latitude": 47.0,
            "longitude": -122.0,
        })

        with patch(
            "app.services.routing_preparation.AsyncSessionLocal"
        ) as session_factory:
            result = await prepare_routing_inputs(
                WAREHOUSE_ID,
                max_orders=1,
                session=session,
            )

        session_factory.assert_not_called()
        self.assertEqual(result["status"], "missing_jobs_or_eligible_vehicles")
        self.assertEqual(session.queries, ["warehouse", "orders", "vehicles"])
        self.assertEqual(session.exit_count, 0)

    async def test_inactive_warehouse_is_rejected_before_inventory_queries(self):
        result, session = await self.prepare_with_warehouse({
            "id": WAREHOUSE_ID,
            "code": "INACTIVE",
            "name": "Inactive warehouse",
            "is_active": False,
            "latitude": 47.0,
            "longitude": -122.0,
        })

        self.assertEqual(result["status"], "warehouse_inactive")
        self.assertEqual(result["message"], "Warehouse is inactive.")
        self.assertEqual(session.queries, ["warehouse"])
        self.assertEqual(result["jobs"], [])
        self.assertEqual(result["vehicles"], [])


class GlobalRoutingPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def prepare_global(self, session):
        with patch(
            "app.services.routing_preparation.AsyncSessionLocal",
            return_value=session,
        ):
            return await prepare_global_routing_inputs()

    async def test_collects_sorted_orders_across_active_warehouses_in_one_snapshot(self):
        warehouse_one = UUID("00000000-0000-0000-0000-000000000001")
        warehouse_two = UUID("00000000-0000-0000-0000-000000000002")
        inactive_warehouse = UUID("00000000-0000-0000-0000-000000000003")
        first_created = datetime(2026, 1, 1, tzinfo=timezone.utc)
        second_created = datetime(2026, 1, 2, tzinfo=timezone.utc)
        session = GlobalFakeSession(
            warehouses=[
                global_warehouse(warehouse_one),
                global_warehouse(warehouse_two, latitude=48.0, longitude=-123.0),
                global_warehouse(inactive_warehouse, active=False),
            ],
            orders=[
                global_order("order-b", warehouse_two, second_created),
                global_order("order-inactive", inactive_warehouse, first_created),
                global_order("order-a", warehouse_one, first_created),
            ],
            drivers=[
                eligible_driver("driver-one", "vehicle-one", warehouse_one),
                eligible_driver("driver-two", "vehicle-two", warehouse_two),
            ],
        )

        result = await self.prepare_global(session)

        self.assertEqual(
            session.statements[0],
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
        )
        self.assertEqual(session.transaction_count, 1)
        self.assertFalse(session.transaction_active)
        self.assertEqual(
            session.queries,
            ["warehouses", "orders", "inactive_orders", "drivers"],
        )
        self.assertEqual(len(result["warehouses"]), 2)
        self.assertEqual(
            [order["order_id"] for order in result["pending_orders"]],
            ["order-a", "order-b"],
        )
        self.assertEqual(
            [job["warehouse_id"] for job in result["jobs"]],
            [str(warehouse_one), str(warehouse_two)],
        )
        self.assertEqual(result["inactive_warehouse_orders"], [{
            "order_id": "order-inactive",
            "warehouse_id": str(inactive_warehouse),
            "reason": "warehouse_inactive",
        }])
        self.assertEqual(result["jobs"][0]["location"], [-122.1, 47.1])
        self.assertEqual(result["jobs"][0]["weight_grams"], 1250)
        self.assertEqual(result["jobs"][0]["volume_cm3"], 200000)
        self.assertEqual(result["counts"], {
            "active_warehouses": 2,
            "pending_orders": 2,
            "inactive_warehouse_orders": 1,
            "prepared_orders": 2,
            "rejected_orders": 0,
            "eligible_drivers": 2,
            "eligible_vehicles": 2,
        })
        self.assertIn("ORDER BY o.created_at ASC, o.id ASC", session.statements[2])
        self.assertIn("w.is_active = TRUE", session.statements[2])
        self.assertIn("w.is_active = FALSE", session.statements[3])

    async def test_invalid_orders_are_returned_with_reasons_and_details(self):
        warehouse_id = UUID("00000000-0000-0000-0000-000000000001")
        created = datetime(2026, 1, 1, tzinfo=timezone.utc)
        invalid_orders = [
            global_order("missing-coordinate", warehouse_id, created, latitude=None),
            global_order("out-of-range", warehouse_id, created, latitude=91),
            global_order(
                "zero-coordinate", warehouse_id, created,
                latitude=0, longitude=0,
            ),
            global_order("missing-load", warehouse_id, created, weight_kg=None),
            global_order("negative-load", warehouse_id, created, volume_m3=-1),
        ]
        session = GlobalFakeSession(
            warehouses=[global_warehouse(warehouse_id)],
            orders=invalid_orders,
        )

        result = await self.prepare_global(session)

        self.assertEqual(len(result["pending_orders"]), len(invalid_orders))
        self.assertEqual(result["counts"]["prepared_orders"], 0)
        self.assertEqual(result["counts"]["rejected_orders"], len(invalid_orders))
        self.assertEqual(
            {order["order_id"]: order["reason"] for order in result["rejected_orders"]},
            {
                "missing-coordinate": "invalid_delivery_coordinates",
                "out-of-range": "invalid_delivery_coordinates",
                "zero-coordinate": "invalid_delivery_coordinates",
                "missing-load": "invalid_order_load",
                "negative-load": "invalid_order_load",
            },
        )
        self.assertEqual(
            result["pending_orders"][0]["latitude"],
            None,
        )

    async def test_deduplicates_physical_vehicle_and_selects_driver_deterministically(self):
        warehouse_id = UUID("00000000-0000-0000-0000-000000000001")
        session = GlobalFakeSession(
            warehouses=[global_warehouse(warehouse_id)],
            drivers=[
                eligible_driver("driver-z", "vehicle-1", warehouse_id),
                eligible_driver("driver-a", "vehicle-1", warehouse_id),
            ],
        )

        result = await self.prepare_global(session)

        self.assertEqual(result["counts"]["eligible_drivers"], 2)
        self.assertEqual(result["counts"]["eligible_vehicles"], 1)
        self.assertEqual(result["vehicles"][0]["vehicle_id"], "vehicle-1")
        self.assertEqual(result["vehicles"][0]["driver_id"], "driver-a")
        self.assertEqual(
            result["vehicles"][0]["home_warehouse_location"],
            {"latitude": 47.0, "longitude": -122.0},
        )

    async def test_conflicting_home_warehouses_raise_validation_error(self):
        warehouse_one = UUID("00000000-0000-0000-0000-000000000001")
        warehouse_two = UUID("00000000-0000-0000-0000-000000000002")
        session = GlobalFakeSession(
            warehouses=[
                global_warehouse(warehouse_one),
                global_warehouse(warehouse_two),
            ],
            drivers=[
                eligible_driver("driver-one", "vehicle-1", warehouse_one),
                eligible_driver("driver-two", "vehicle-1", warehouse_two),
            ],
        )

        with self.assertRaisesRegex(ValueError, "conflicting home warehouses"):
            await self.prepare_global(session)

    async def test_conflicting_capacities_raise_validation_error(self):
        warehouse_id = UUID("00000000-0000-0000-0000-000000000001")
        session = GlobalFakeSession(
            warehouses=[global_warehouse(warehouse_id)],
            drivers=[
                eligible_driver("driver-one", "vehicle-1", warehouse_id),
                eligible_driver(
                    "driver-two", "vehicle-1", warehouse_id,
                    max_weight_kg=101,
                ),
            ],
        )

        with self.assertRaisesRegex(ValueError, "conflicting weight or volume capacities"):
            await self.prepare_global(session)

    async def test_missing_inactive_or_invalid_home_depot_is_rejected(self):
        active_id = UUID("00000000-0000-0000-0000-000000000001")
        inactive_id = UUID("00000000-0000-0000-0000-000000000002")
        missing_id = UUID("00000000-0000-0000-0000-000000000003")
        cases = [
            (
                [global_warehouse(active_id)],
                missing_id,
                "missing or inactive home warehouse",
            ),
            (
                [
                    global_warehouse(active_id),
                    global_warehouse(inactive_id, active=False),
                ],
                inactive_id,
                "missing or inactive home warehouse",
            ),
            (
                [global_warehouse(active_id, latitude=None)],
                active_id,
                "invalid depot coordinates",
            ),
        ]

        for warehouses, home_id, message in cases:
            with self.subTest(message=message, home_id=home_id):
                session = GlobalFakeSession(
                    warehouses=warehouses,
                    drivers=[
                        eligible_driver("driver-one", "vehicle-1", home_id)
                    ],
                )
                with self.assertRaisesRegex(ValueError, message):
                    await self.prepare_global(session)

    async def test_unavailable_drivers_inactive_vehicles_and_busy_routes_are_excluded(self):
        warehouse_id = UUID("00000000-0000-0000-0000-000000000001")
        session = GlobalFakeSession(
            warehouses=[global_warehouse(warehouse_id)],
            drivers=[
                eligible_driver("eligible", "vehicle-1", warehouse_id),
                eligible_driver(
                    "unavailable", "vehicle-2", warehouse_id,
                    driver_status="offline",
                ),
                eligible_driver(
                    "inactive-vehicle", "vehicle-3", warehouse_id,
                    vehicle_is_active=False,
                ),
                eligible_driver(
                    "busy-route", "vehicle-4", warehouse_id,
                    has_active_route=True,
                ),
                eligible_driver(
                    "zero-capacity", "vehicle-5", warehouse_id,
                    max_volume_m3=0,
                ),
            ],
        )

        result = await self.prepare_global(session)
        driver_query = session.statements[4]

        self.assertEqual(
            [driver["driver_id"] for driver in result["eligible_drivers"]],
            ["eligible"],
        )
        self.assertEqual(result["counts"]["eligible_vehicles"], 1)
        self.assertIn("d.status::text = 'available'", driver_query)
        self.assertIn("v.is_active = TRUE", driver_query)
        self.assertIn("v.max_weight_kg > 0", driver_query)
        self.assertIn("v.max_volume_m3 > 0", driver_query)
        self.assertIn("'planned'", driver_query)
        self.assertIn("'in_progress'", driver_query)
        self.assertIn("route_driver.vehicle_id = v.id", driver_query)

    async def test_vehicle_is_excluded_when_first_driver_has_active_route(self):
        warehouse_id = UUID("00000000-0000-0000-0000-000000000001")
        session = GlobalFakeSession(
            warehouses=[global_warehouse(warehouse_id)],
            drivers=[
                eligible_driver(
                    "driver-a", "vehicle-1", warehouse_id,
                    has_active_route=True,
                ),
                eligible_driver("driver-b", "vehicle-1", warehouse_id),
            ],
        )

        result = await self.prepare_global(session)

        self.assertEqual(result["eligible_drivers"], [])
        self.assertEqual(result["vehicles"], [])

    async def test_vehicle_is_excluded_when_another_linked_driver_has_active_route(self):
        warehouse_id = UUID("00000000-0000-0000-0000-000000000001")
        session = GlobalFakeSession(
            warehouses=[global_warehouse(warehouse_id)],
            drivers=[
                eligible_driver("driver-a", "vehicle-1", warehouse_id),
                eligible_driver(
                    "driver-z", "vehicle-1", warehouse_id,
                    has_active_route=True,
                ),
            ],
        )

        result = await self.prepare_global(session)

        self.assertEqual(result["eligible_drivers"], [])
        self.assertEqual(result["vehicles"], [])

    async def test_vehicle_remains_eligible_when_no_linked_driver_has_active_route(self):
        warehouse_id = UUID("00000000-0000-0000-0000-000000000001")
        session = GlobalFakeSession(
            warehouses=[global_warehouse(warehouse_id)],
            drivers=[
                eligible_driver("driver-a", "vehicle-1", warehouse_id),
                eligible_driver("driver-b", "vehicle-1", warehouse_id),
            ],
        )

        result = await self.prepare_global(session)

        self.assertEqual(
            [driver["driver_id"] for driver in result["eligible_drivers"]],
            ["driver-a", "driver-b"],
        )
        self.assertEqual(
            [vehicle["vehicle_id"] for vehicle in result["vehicles"]],
            ["vehicle-1"],
        )


class RoutingPreparationRemainingTests(unittest.IsolatedAsyncioTestCase):
    async def prepare_with_warehouse(self, warehouse):
        session = FakeSession(warehouse)
        with patch(
            "app.services.routing_preparation.AsyncSessionLocal",
            return_value=session,
        ):
            result = await prepare_routing_inputs(WAREHOUSE_ID, max_orders=1)
        return result, session

    async def test_unknown_warehouse_keeps_existing_result(self):
        result, session = await self.prepare_with_warehouse(None)

        self.assertEqual(
            result["status"],
            "warehouse_not_found_or_inactive",
        )
        self.assertEqual(session.queries, ["warehouse"])

    async def test_inactive_warehouse_batch_never_invokes_optimization(self):
        session = FakeSession({
            "id": WAREHOUSE_ID,
            "code": "INACTIVE",
            "name": "Inactive warehouse",
            "is_active": False,
            "latitude": 47.0,
            "longitude": -122.0,
        })
        optimizer = AsyncMock()
        request = BatchRoutingPreviewRequest(
            warehouse_id=WAREHOUSE_ID,
            batches=[
                RoutingBatchDefinitionRequest(
                    batch_number=1,
                    offset=0,
                    max_orders=1,
                )
            ],
        )

        with (
            patch(
                "app.services.routing_preparation.AsyncSessionLocal",
                return_value=session,
            ),
            patch(
                "app.services.batch_assignment.AsyncSessionLocal",
                return_value=session,
            ),
            patch(
                "app.services.batch_routing_optimization.preview_route_optimization",
                new=optimizer,
            ),
        ):
            result = await optimize_routing_batches_preview(request)

        optimizer.assert_not_awaited()
        self.assertEqual(
            result["status"],
            "batch_optimization_preview_partial",
        )
        batch_result = result["results"][0]
        self.assertEqual(batch_result["assignment_status"], "unassignable")
        self.assertEqual(batch_result["optimization_status"], "skipped")
        self.assertEqual(batch_result["reason"], "Warehouse is inactive.")
        self.assertEqual(session.queries, ["warehouse"])
