"""Run black-box smoke or complete delivery scenarios against configured APIs."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from tests.e2e_simulator.client import ApiClient, RequestTiming, percentile
from tests.e2e_simulator.config import Settings
from tests.e2e_simulator.images import png_bytes


class Report:
    def __init__(self, scenario: str, run_id: str):
        self.scenario = scenario
        self.run_id = run_id
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.timings: list[RequestTiming] = []
        self.checks: list[dict] = []
        self.phases: dict[str, float] = {}
        self.entity_ids: dict[str, list[str]] = {}
        self.capability_gaps: list[str] = []
        self.event_accepted_at_ns: dict[str, int] = {}
        self.outcome = "running"

    def check(self, name: str, passed: bool, detail: str) -> None:
        self.checks.append({"name": name, "passed": bool(passed), "detail": detail})

    def require(self, name: str, condition: bool, detail: str) -> None:
        self.check(name, condition, detail)
        if not condition:
            raise AssertionError(f"{name}: {detail}")

    def add_id(self, category: str, identifier: str) -> None:
        self.entity_ids.setdefault(category, []).append(str(identifier))

    def start_phase(self) -> int:
        return time.perf_counter_ns()

    def finish_phase(self, name: str, started: int) -> None:
        self.phases[name] = round((time.perf_counter_ns() - started) / 1_000_000, 3)

    def as_dict(self, target: str | None = None) -> dict:
        buckets: dict[str, list[float]] = {}
        for item in self.timings:
            buckets.setdefault(f"{item.method} {item.path}", []).append(item.elapsed_ms)
        latency_summary = {}
        for endpoint, values in sorted(buckets.items()):
            latency_summary[endpoint] = {
                "count": len(values), "min_ms": round(min(values), 3),
                "mean_ms": round(statistics.fmean(values), 3),
                "p50_ms": percentile(values, 0.50), "p95_ms": percentile(values, 0.95),
                "max_ms": round(max(values), 3),
            }
        return {
            "scenario": self.scenario, "run_id": self.run_id,
            "environment": os.getenv("E2E_ENVIRONMENT", "") or "unspecified",
            "target": target, "started_at": self.started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "outcome": self.outcome, "phase_timings_ms": self.phases,
            "request_timing_summary": latency_summary,
            "requests": [item.__dict__ for item in self.timings],
            "checks": self.checks, "generated_entity_ids": self.entity_ids,
            "capability_gaps": self.capability_gaps,
            "secrets_or_personal_fields_included": False,
        }


class FleetSocket:
    """Capture Control Tower events through Core API's authenticated WS proxy."""

    def __init__(self, uri: str, origin: str, access_token: str, timeout_s: float):
        self.uri = uri
        self.origin = origin
        self.access_token = access_token
        self.timeout_s = timeout_s
        self.messages: list[dict] = []
        self.error: str | None = None
        self._task: asyncio.Task | None = None
        self._connected = asyncio.Event()
        self._stopped = False

    async def start(self) -> None:
        self._task = asyncio.create_task(self._listen(), name="e2e-fleet-websocket")
        try:
            await asyncio.wait_for(self._connected.wait(), timeout=self.timeout_s)
        except asyncio.TimeoutError as exc:
            raise RuntimeError("Fleet WebSocket did not connect before timeout.") from exc
        if self.error:
            raise RuntimeError("Fleet WebSocket failed: " + self.error)

    async def _listen(self) -> None:
        try:
            from websockets import connect

            async with connect(
                self.uri,
                extra_headers={
                    "Cookie": f"access_token={self.access_token}",
                    "Origin": self.origin,
                },
                open_timeout=self.timeout_s, close_timeout=2, ping_interval=15,
            ) as socket:
                self._connected.set()
                while not self._stopped:
                    raw = await socket.recv()
                    try:
                        message = json.loads(raw)
                        if isinstance(message, dict):
                            self.messages.append(message)
                    except (TypeError, json.JSONDecodeError):
                        continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.error = type(exc).__name__
            self._connected.set()

    async def wait_for(self, predicate, timeout_s: float, after_index: int = 0) -> dict | None:
        deadline = time.perf_counter() + timeout_s
        checked = after_index
        while time.perf_counter() < deadline:
            for message in self.messages[checked:]:
                if predicate(message):
                    return message
            checked = len(self.messages)
            if self.error:
                return None
            await asyncio.sleep(0.05)
        return None

    async def close(self) -> None:
        self._stopped = True
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


def _ws_uri(base_url: str) -> str:
    parsed = urlsplit(base_url)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return urlunsplit((scheme, parsed.netloc, "/api/control-tower/ws/fleet", "", ""))


async def _health(client: ApiClient, report: Report, path: str, name: str) -> None:
    try:
        response = await client.request("GET", path, expected=200)
    except (httpx.RequestError, AssertionError) as exc:
        report.check(f"health:{name}", False, str(exc))
        return
    report.check(f"health:{name}", True, f"HTTP {response.status_code}")


async def _openapi_routes(client: ApiClient, report: Report, name: str, required_paths: set[str]) -> None:
    try:
        openapi = await client.json("GET", "/openapi.json", expected=200)
        paths = openapi.get("paths", {}) if isinstance(openapi, dict) else {}
        missing = sorted(required_paths.difference(paths))
        report.check(f"{name}-openapi-contract", not missing,
                     "Required routes are documented." if not missing else "Missing routes: " + ", ".join(missing))
    except (httpx.RequestError, AssertionError) as exc:
        report.check(f"{name}-openapi-contract", False, str(exc))


async def preflight(settings: Settings, report: Report) -> None:
    client = ApiClient(settings.core_api_url, settings.public_origin, settings.request_timeout_s, report.timings, "preflight")
    try:
        await _health(client, report, "/health/live", "core-api-live")
        await _health(client, report, "/health/ready", "core-api-ready")
        await _openapi_routes(client, report, "core-api", {
            "/auth/login", "/api/users/{user_id}/request", "/api/track/{code}",
            "/api/control-tower/snapshot", "/api/control-tower/dispatch/optimize",
            "/driver/dashboard", "/driver/events", "/driver/pod",
        })

        if settings.control_tower_url:
            ct = ApiClient(settings.control_tower_url, settings.public_origin, settings.request_timeout_s, report.timings, "preflight-control-tower")
            try:
                await _health(ct, report, "/health/live", "control-tower-live")
                await _health(ct, report, "/health/ready", "control-tower-ready")
                await _openapi_routes(ct, report, "control-tower", {"/rescue/{route_id}"})
            finally:
                await ct.close()
        else:
            report.capability_gaps.append("Control Tower health URL not configured; Core API WebSocket/snapshot can still be checked in a full run.")

        if settings.driver_gateway_url:
            gateway = ApiClient(settings.driver_gateway_url, settings.public_origin, settings.request_timeout_s, report.timings, "preflight-driver-gateway")
            try:
                await _health(gateway, report, "/health/live", "driver-gateway-live")
                await _health(gateway, report, "/health/ready", "driver-gateway-ready")
                await _openapi_routes(gateway, report, "driver-gateway", {"/driver/events", "/driver/pod"})
            finally:
                await gateway.close()
        else:
            report.capability_gaps.append("Driver Gateway health URL not configured; the full driver flow will exercise it through Core API's proxy.")
        report.capability_gaps.append("Routing Worker has no HTTP health endpoint; readiness is verified through dispatch and terminal event convergence.")
        report.capability_gaps.append("No public MinIO object read/HEAD endpoint exists; POD metadata counts can be verified, object bytes cannot be independently read through application APIs.")
    finally:
        await client.close()


async def _login(settings: Settings, report: Report, role: str) -> tuple[ApiClient, dict]:
    credential = settings.actors[role]
    client = ApiClient(settings.core_api_url, settings.public_origin, settings.request_timeout_s, report.timings, role)
    session = await client.json("POST", "/auth/login", json_body={
        credential.identifier_field: credential.identifier, "password": credential.password,
    }, expected=200)
    report.require(f"auth:{role}:role", role in session.get("roles", []), f"Authenticated account has the {role} role.")
    report.require(f"auth:{role}:cookie", bool(client.http.cookies.get("access_token")), "Login set an access-token cookie.")
    me = await client.json("GET", "/auth/me", expected=200)
    report.require(f"auth:{role}:identity", me.get("user_id") == session.get("user_id"), "Authenticated identity matches the login response.")
    report.add_id(f"{role}_user", me["user_id"])
    return client, me


async def _wait_for_driver_receipt(
    driver: ApiClient, report: Report, event_id: str, timeout_s: float,
    initial_s: float, maximum_s: float,
) -> dict:
    deadline = time.perf_counter() + timeout_s
    interval = initial_s
    while time.perf_counter() < deadline:
        result = await driver.json("GET", f"/driver/events/status?event_id={event_id}", expected=200)
        item = result.get("events", [{}])[0]
        if item.get("status") == "committed":
            accepted_at = report.event_accepted_at_ns.get(event_id)
            if accepted_at is not None:
                report.phases[f"driver_event_to_commit_{event_id[:8]}"] = round((time.perf_counter_ns() - accepted_at) / 1_000_000, 3)
            return item
        if item.get("status") == "rejected":
            raise AssertionError("Driver event rejected: " + str(item.get("reject_reason") or "reason unavailable"))
        await asyncio.sleep(interval)
        interval = min(interval * 1.5, maximum_s)
    raise TimeoutError(f"Driver event {event_id} did not reach a terminal processing receipt in {timeout_s:g}s.")


async def _wait_for_order_status(
    customer: ApiClient, user_id: str, order_id: str, expected_status: str,
    settings: Settings,
) -> tuple[dict, float]:
    started = time.perf_counter()
    deadline = started + settings.convergence_timeout_s
    interval = settings.poll_initial_s
    latest: dict = {}
    while time.perf_counter() < deadline:
        latest = await customer.json("GET", f"/api/users/{user_id}/orders/{order_id}", expected=200)
        if latest.get("status") == expected_status:
            return latest, (time.perf_counter() - started) * 1000
        await asyncio.sleep(interval)
        interval = min(interval * 1.5, settings.poll_max_s)
    raise TimeoutError(f"Order {order_id} did not reach {expected_status}; last status was {latest.get('status', 'unknown')}.")


async def _wait_for_route(
    dispatcher: ApiClient, order_ids: set[str], settings: Settings,
) -> tuple[dict, float]:
    started = time.perf_counter()
    deadline = started + settings.convergence_timeout_s
    interval = settings.poll_initial_s
    while time.perf_counter() < deadline:
        snapshot = await dispatcher.json("GET", "/api/control-tower/snapshot", expected=200)
        for route in snapshot.get("routes", []):
            route_orders = {str(stop.get("order_id")) for stop in route.get("stops", [])}
            if order_ids.issubset(route_orders):
                return route, (time.perf_counter() - started) * 1000
        await asyncio.sleep(interval)
        interval = min(interval * 1.5, settings.poll_max_s)
    raise TimeoutError("The dispatched orders were not visible together on an active route before the convergence deadline.")


async def _send_driver_event(driver: ApiClient, report: Report, event: dict) -> str:
    event_id = str(uuid.uuid4())
    payload = {"event_id": event_id, "timestamp": datetime.now(timezone.utc).isoformat(), **event}
    response = await driver.json("POST", "/driver/events", json_body=payload, expected=202)
    report.event_accepted_at_ns[event_id] = time.perf_counter_ns()
    accepted_id = response.get("event_id")
    report.require("driver-event-accepted", accepted_id == event_id, "Gateway accepted the generated event ID.")
    report.add_id("driver_event", event_id)
    return event_id


async def _wait_ws(
    socket: FleetSocket, report: Report, name: str, predicate, timeout_s: float,
    after_index: int = 0, started_ns: int | None = None,
) -> dict | None:
    message = await socket.wait_for(predicate, timeout_s, after_index)
    if message is not None and started_ns is not None:
        report.phases[f"websocket_{name}"] = round((time.perf_counter_ns() - started_ns) / 1_000_000, 3)
    report.check(name, message is not None, "Expected WebSocket delta received." if message else "Expected WebSocket delta was not observed before its event deadline.")
    return message


async def run_full(settings: Settings, report: Report, inject_failed_delivery: bool = False) -> None:
    settings.validate_full_run()
    await preflight(settings, report)
    required_health = [row for row in report.checks if row["name"].startswith("health:")]
    report.require("service-readiness", all(row["passed"] for row in required_health), "Configured service health probes passed.")

    clients: list[ApiClient] = []
    socket: FleetSocket | None = None
    try:
        customer, customer_me = await _login(settings, report, "customer")
        clients.append(customer)
        merchant, merchant_me = await _login(settings, report, "merchant")
        clients.append(merchant)
        dispatcher, dispatcher_me = await _login(settings, report, "dispatcher")
        clients.append(dispatcher)
        fleet_manager, fleet_me = await _login(settings, report, "fleet_manager")
        clients.append(fleet_manager)
        driver, driver_me = await _login(settings, report, "driver")
        clients.append(driver)

        if customer_me.get("email") and not settings.confirm_delivery_email:
            raise ValueError("Customer order creation may email this account; set E2E_CONFIRM_DELIVERY_EMAIL=true only for a dedicated test mailbox.")

        merchant_company = await merchant.json("GET", "/merchant/me", expected=200)
        merchant_id = str(merchant_company["merchant"]["id"])
        report.check("merchant-session", bool(merchant_id), "Merchant API resolves its company.")
        sellers = await customer.json("GET", f"/api/users/{customer_me['user_id']}/request/sellers", expected=200)
        report.require("merchant-eligible-for-customer", any(str(item.get("id")) == merchant_id for item in sellers), "The authenticated merchant is available in customer order creation.")

        profile = await driver.json("GET", "/driver/profile", expected=200)
        report.require("driver-ready", profile.get("status") == "available" and profile.get("vehicle"), "Configured driver is approved, available, and has an assigned vehicle.")
        report.require("driver-identity", profile.get("user_id") == driver_me.get("user_id"), "Driver profile belongs to the configured login.")
        snapshot = await dispatcher.json("GET", "/api/control-tower/snapshot", expected=200)
        fleet_snapshot = await fleet_manager.json("GET", "/api/control-tower/snapshot", expected=200)
        report.require("fleet-manager-observer", isinstance(fleet_snapshot.get("warehouses"), list), "Fleet manager can read the operations snapshot.")
        report.require("driver-has-warehouse", any(row.get("driver_id") == profile.get("user_id") and row.get("home_warehouse_id") for row in snapshot.get("drivers", [])), "Driver has an operational home warehouse.")

        # Role boundaries are checked before any order is created.
        denied = await fleet_manager.request("POST", "/api/control-tower/dispatch/optimize", json_body={
            "warehouse_id": str(uuid.uuid4()), "order_ids": [str(uuid.uuid4())],
            "vehicle_ids": [str(uuid.uuid4())],
            "shift_start": datetime.now(timezone.utc).isoformat(),
            "shift_end": (datetime.now(timezone.utc) + timedelta(hours=settings.shift_duration_hours)).isoformat(),
        })
        report.check("fleet-manager-cannot-dispatch", denied.status_code == 403, f"Expected 403, got {denied.status_code}.")
        customer_denied = await customer.request("GET", "/driver/dashboard")
        report.check("customer-cannot-read-driver-dashboard", customer_denied.status_code == 403, f"Expected 403, got {customer_denied.status_code}.")

        socket_token = fleet_manager.http.cookies.get("access_token")
        report.require("fleet-websocket-cookie", bool(socket_token), "Fleet manager session cookie is available for the WebSocket proxy.")
        socket = FleetSocket(_ws_uri(settings.core_api_url), settings.public_origin, socket_token, settings.request_timeout_s)
        await socket.start()
        await socket.wait_for(lambda message: message.get("type") == "snapshot", min(settings.request_timeout_s, 5.0))
        report.require("fleet-websocket-snapshot", any(message.get("type") == "snapshot" for message in socket.messages), "WebSocket delivered its initial fleet snapshot.")

        run_tag = report.run_id[:8]
        unique_addresses = list(dict.fromkeys(address.strip() for address in settings.delivery_addresses))
        report.require("distinct-test-stops", len(unique_addresses) >= 2, "At least two distinct delivery addresses are configured.")
        created_orders: list[dict] = []
        create_started = report.start_phase()
        for index, address in enumerate(unique_addresses[:2], 1):
            idempotency_key = f"e2e:{report.run_id}:{index}"
            payload = {
                "seller_id": merchant_id,
                "recipient_name": f"E2E {run_tag} Stop {index}",
                "recipient_phone": settings.recipient_phone,
                "delivery_address": address,
                "weight_kg": settings.parcel_weight_kg,
                "volume_m3": settings.parcel_volume_m3,
            }
            first_response = await customer.request(
                "POST", f"/api/users/{customer_me['user_id']}/request", json_body=payload,
                headers={"Idempotency-Key": idempotency_key}, expected=201,
            )
            first = first_response.json()
            report.require(f"order-created-{index}", bool(first.get("order_id") and first.get("delivery_otp")), "Customer order and Redis-backed delivery code were created.")
            created_orders.append({"order_id": str(first["order_id"]), "tracking_token": first["tracking_token"], "code": first["delivery_otp"], "payload": payload, "idempotency_key": idempotency_key})
            report.add_id("order", first["order_id"])
            # Explicit same-key replay verifies the public idempotency contract;
            # the simulator never retries a timed-out POST automatically.
            if index == 1:
                duplicate_response = await customer.request(
                    "POST", f"/api/users/{customer_me['user_id']}/request", json_body=payload,
                    headers={"Idempotency-Key": idempotency_key}, expected=200,
                )
                duplicate = duplicate_response.json()
                report.check("order-idempotency-replay", duplicate.get("order_id") == first.get("order_id") and duplicate.get("created") is False,
                             "Same idempotency key resolves to the original order without creating another.")
        report.finish_phase("customer_order_creation_and_idempotency", create_started)
        customer_orders = await customer.json(
            "GET", f"/api/users/{customer_me['user_id']}/orders?tab=active&limit=50", expected=200,
        )
        visible_order_ids = {str(item.get("id")) for item in customer_orders.get("items", [])}
        report.check("customer-order-list", all(order["order_id"] in visible_order_ids for order in created_orders),
                     "New orders appear in the authenticated customer's active order list.")
        first_tracking_token = created_orders[0]["tracking_token"]
        searched_orders = await customer.json(
            "GET", f"/api/users/{customer_me['user_id']}/orders?tab=all&q={first_tracking_token}", expected=200,
        )
        report.check("customer-order-search", any(item.get("tracking_token") == first_tracking_token for item in searched_orders.get("items", [])),
                     "Customer order search finds the new order by tracking code.")

        handoff_started = report.start_phase()
        for index, order in enumerate(created_orders, 1):
            detail = await merchant.json("GET", f"/merchant/orders/{order['order_id']}", expected=200)
            report.check(f"merchant-sees-order-{index}", detail.get("id") == order["order_id"] or detail.get("order_id") == order["order_id"],
                         "Merchant can retrieve the customer's new order.")
            send = await merchant.json("POST", f"/merchant/orders/{order['order_id']}/send", json_body={
                "parcel_confirmed": True,
                "parcel": {
                    "weight_kg": order["payload"]["weight_kg"],
                    "volume_m3": order["payload"]["volume_m3"],
                },
            }, expected=200)
            report.require(f"merchant-handoff-{index}", send.get("status") == "sent", "Merchant confirmed parcel dimensions and handed the order to warehouse operations.")
            detail, visible_ms = await _wait_for_order_status(customer, customer_me["user_id"], order["order_id"], "pending", settings)
            report.phases[f"handoff_to_pending_order_{index}"] = round(visible_ms, 3)
            order["warehouse_id"] = str(detail.get("warehouse_id"))
            report.check(f"warehouse-assigned-{index}", order["warehouse_id"] not in ("None", ""), "Merchant handoff assigned an active warehouse.")
        report.finish_phase("merchant_handoff_and_warehouse_assignment", handoff_started)

        warehouse_ids = {order["warehouse_id"] for order in created_orders}
        report.require("single-warehouse-test-batch", len(warehouse_ids) == 1, "Configured test addresses route to one warehouse; otherwise dispatch is not attempted.")
        warehouse_id = next(iter(warehouse_ids))
        eligible = [row for row in snapshot.get("drivers", [])
                    if row.get("driver_id") == profile.get("user_id")
                    and row.get("home_warehouse_id") == warehouse_id
                    and row.get("availability_status") == "available"
                    and row.get("vehicle", {}).get("is_active")]
        report.require("driver-vehicle-eligible", bool(eligible), "Configured driver and active vehicle serve the selected warehouse.")
        vehicle_id = str(eligible[0]["vehicle"]["vehicle_id"])

        shift_start = datetime.now(timezone.utc) - timedelta(minutes=1)
        shift_end = datetime.now(timezone.utc) + timedelta(hours=settings.shift_duration_hours)
        dispatch_started = report.start_phase()
        dispatch_socket_mark = len(socket.messages)
        dispatch = await dispatcher.json("POST", "/api/control-tower/dispatch/optimize", json_body={
            "warehouse_id": warehouse_id,
            "order_ids": [order["order_id"] for order in created_orders],
            "vehicle_ids": [vehicle_id],
            "shift_start": shift_start.isoformat(), "shift_end": shift_end.isoformat(),
        }, expected=202)
        dispatch_accepted_ns = time.perf_counter_ns()
        report.add_id("dispatch_event", dispatch["event_id"])
        route, route_visibility_ms = await _wait_for_route(
            dispatcher, {order["order_id"] for order in created_orders}, settings,
        )
        report.phases["dispatch_to_route_visibility"] = round(route_visibility_ms, 3)
        report.finish_phase("dispatch_request_to_route_visibility", dispatch_started)
        route_id = str(route["route_id"])
        report.add_id("route", route_id)
        report.require("route-stop-sequence", len(route.get("stops", [])) >= 2 and
                       [stop.get("sequence") for stop in route["stops"]] == sorted(stop.get("sequence") for stop in route["stops"]),
                       "VROOM published at least two route stops in sequence order.")
        selected_vehicle = eligible[0]["vehicle"]
        report.require("route-capacity", route.get("total_weight_kg", 0) <= selected_vehicle.get("max_weight_kg", 0)
                       and route.get("total_volume_m3", 0) <= selected_vehicle.get("max_volume_m3", 0),
                       "Route parcel totals fit the assigned vehicle's configured weight and volume capacity.")
        report.check("route-driver-assignment", route.get("driver_id") == profile.get("user_id"), "Route assigned to the configured driver." if route.get("driver_id") == profile.get("user_id") else "Route was assigned to a different driver; execution stopped to avoid acting as another user.")
        report.require("route-driver-assignment", route.get("driver_id") == profile.get("user_id"), "The assigned route belongs to the configured driver.")

        completed_dispatch = await socket.wait_for(
            lambda message: message.get("type") == "dispatch.completed" and message.get("request_event_id") == dispatch["event_id"],
            settings.convergence_timeout_s, dispatch_socket_mark,
        )
        report.check("dispatch-websocket-completion", completed_dispatch is not None,
                     "Control Tower broadcast the matching dispatch completion event." if completed_dispatch else "No matching dispatch.completed WebSocket event was observed.")
        if completed_dispatch:
            report.phases["dispatch_accept_to_websocket_completion"] = round((time.perf_counter_ns() - dispatch_accepted_ns) / 1_000_000, 3)

        route_started = await driver.json("POST", f"/driver/routes/{route_id}/accept", json_body={}, expected=200)
        report.check("driver-accept-route", route_started.get("status") == "in_progress", "Driver accepted the planned route.")
        route_start_socket_mark = len(socket.messages)
        route_start_event = await _send_driver_event(driver, report, {"event_type": "route.started", "route_id": route_id})
        await _wait_for_driver_receipt(driver, report, route_start_event, settings.convergence_timeout_s, settings.poll_initial_s, settings.poll_max_s)
        await _wait_ws(socket, report, "route-started-websocket-delta",
            lambda message: message.get("type") == "driver.updated" and message.get("driver_id") == profile["user_id"] and message.get("route_status") == "in_progress",
            min(settings.convergence_timeout_s, 20.0), route_start_socket_mark,
            report.event_accepted_at_ns[route_start_event])

        driver_db_route = await driver.json("GET", f"/driver/routes/{route_id}", expected=200)
        warehouse_location = driver_db_route["warehouse"]
        first_stop = route["stops"][0]
        location_socket_mark = len(socket.messages)
        location_event_id = await _send_driver_event(driver, report, {
            "event_type": "driver.location.updated", "current_route_id": route_id,
            "latitude": warehouse_location["latitude"], "longitude": warehouse_location["longitude"],
        })
        location_delta = await _wait_ws(socket, report, "location-websocket-delta",
            lambda message: message.get("type") == "driver.updated" and message.get("driver_id") == profile["user_id"] and message.get("current_route_id") == route_id and message.get("lat") == warehouse_location["latitude"] and message.get("lng") == warehouse_location["longitude"],
            min(settings.convergence_timeout_s, 20.0), location_socket_mark,
            report.event_accepted_at_ns[location_event_id])
        report.check("location-live-state", location_delta is not None,
                     "The exact GPS coordinates were observed in Control Tower live state." if location_delta else "The location event was accepted but matching live coordinates were not observed.")

        pickup_socket_mark = len(socket.messages)
        pickup_id = await _send_driver_event(driver, report, {
            "event_type": "pickup.confirmed", "route_id": route_id,
            "scanned_order_ids": [stop["order_id"] for stop in route["stops"]],
        })
        await _wait_for_driver_receipt(driver, report, pickup_id, settings.convergence_timeout_s, settings.poll_initial_s, settings.poll_max_s)
        pickup_delta = await socket.wait_for(
            lambda message: message.get("type") == "pickup.confirmed" and message.get("route_id") == route_id,
            min(settings.convergence_timeout_s, 20.0), pickup_socket_mark,
        )
        report.check("pickup-websocket-delta", pickup_delta is not None,
                     "Pickup confirmation reached the fleet WebSocket." if pickup_delta else "Pickup was persisted by Routing Worker but Control Tower emitted no pickup delta (known contract mismatch: event has scanned_order_ids, while consumer expects order_id).")
        if pickup_delta:
            report.phases["websocket_pickup-confirmed"] = round((time.perf_counter_ns() - report.event_accepted_at_ns[pickup_id]) / 1_000_000, 3)

        driver_db_route = await driver.json("GET", f"/driver/routes/{route_id}", expected=200)
        report.check("pickup-persisted", driver_db_route.get("pickup_confirmed") is True, "Driver route read model reflects pickup persistence.")
        stops = sorted(driver_db_route.get("stops", []), key=lambda stop: stop["sequence"])
        order_by_id = {order["order_id"]: order for order in created_orders}
        failed_order_id: str | None = None
        for index, stop in enumerate(stops, 1):
            stop_started = report.start_phase()
            order_id = str(stop["order_id"])
            order_test_data = order_by_id[order_id]
            arrival_socket_mark = len(socket.messages)
            arrival = await _send_driver_event(driver, report, {
                "event_type": "stop.arrived", "current_route_id": route_id,
                "order_id": order_id, "latitude": stop["latitude"], "longitude": stop["longitude"],
            })
            await _wait_for_driver_receipt(driver, report, arrival, settings.convergence_timeout_s, settings.poll_initial_s, settings.poll_max_s)
            await _wait_ws(socket, report, f"arrival-websocket-delta-{index}",
                lambda message: message.get("type") == "driver.updated" and message.get("driver_id") == profile["user_id"] and message.get("at_order_id") == order_id,
                min(settings.convergence_timeout_s, 20.0), arrival_socket_mark,
                report.event_accepted_at_ns[arrival])

            if inject_failed_delivery and index == len(stops):
                failed_order_id = order_id
                failed_socket_mark = len(socket.messages)
                failed_event = await _send_driver_event(driver, report, {
                    "event_type": "delivery.failed", "current_route_id": route_id,
                    "order_id": order_id, "latitude": stop["latitude"], "longitude": stop["longitude"],
                    "failure_reason": "recipient_unavailable",
                    "failure_notes": "E2E resilience scenario: recipient unavailable.",
                    "return_to_hub": False,
                })
                await _wait_for_driver_receipt(driver, report, failed_event, settings.convergence_timeout_s, settings.poll_initial_s, settings.poll_max_s)
                await _wait_ws(socket, report, f"failed-delivery-websocket-{index}",
                    lambda message: message.get("type") in {"route.progress", "route.completed"} and message.get("route_id") == route_id and message.get("failed", 0) >= 1,
                    min(settings.convergence_timeout_s, 20.0), failed_socket_mark,
                    report.event_accepted_at_ns[failed_event])
                detail, visibility_ms = await _wait_for_order_status(customer, customer_me["user_id"], order_id, "attempt_failed", settings)
                report.phases[f"delivery_failure_to_customer_visibility_{index}"] = round(visibility_ms, 3)
                tracking = await customer.json("GET", f"/api/track/{order_test_data['tracking_token']}", expected=200)
                report.check(f"failed-delivery-customer-visible-{index}", tracking.get("status") == "Delivery attempted" and detail.get("status") == "attempt_failed",
                             "Failed attempt is persisted and visible to customer tracking.")
                report.finish_phase(f"failed_stop_{index}", stop_started)
                continue

            await driver.json("POST", f"/driver/routes/{route_id}/stops/{order_id}/verify-otp", json_body={
                "code": (order_test_data["code"][:-1] + ("0" if order_test_data["code"][-1] != "0" else "1")),
            }, expected=422)
            report.check(f"otp-rejects-wrong-code-{index}", True, "Wrong delivery code rejected with HTTP 422.")
            await driver.json("POST", f"/driver/routes/{route_id}/stops/{order_id}/verify-otp", json_body={"code": order_test_data["code"]}, expected=200)
            otp_socket_mark = len(socket.messages)
            otp_event = await _send_driver_event(driver, report, {
                "event_type": "delivery.otp_verified", "route_id": route_id, "order_id": order_id,
            })
            await _wait_for_driver_receipt(driver, report, otp_event, settings.convergence_timeout_s, settings.poll_initial_s, settings.poll_max_s)
            await _wait_ws(socket, report, f"otp-websocket-delta-{index}",
                lambda message: message.get("type") == "delivery.otp_verified" and message.get("route_id") == route_id and message.get("order_id") == order_id,
                min(settings.convergence_timeout_s, 20.0), otp_socket_mark,
                report.event_accepted_at_ns[otp_event])

            pod_started = report.start_phase()
            for photo_number in range(2):
                pod_socket_mark = len(socket.messages)
                file_bytes = png_bytes(index * 10 + photo_number)
                response = await driver.request(
                    "POST", "/driver/pod",
                    data={"event_id": str(uuid.uuid4()), "route_id": route_id, "order_id": order_id},
                    files={"file": (f"proof-{index}-{photo_number}.png", file_bytes, "image/png")},
                    expected=202,
                )
                pod_event = response.json().get("event_id")
                report.add_id("driver_event", pod_event)
                report.event_accepted_at_ns[pod_event] = time.perf_counter_ns()
                await _wait_for_driver_receipt(driver, report, pod_event, settings.convergence_timeout_s, settings.poll_initial_s, settings.poll_max_s)
                await _wait_ws(socket, report, f"pod-websocket-delta-{index}-{photo_number + 1}",
                    lambda message: message.get("type") == "pod.captured" and message.get("route_id") == route_id and message.get("order_id") == order_id and message.get("event_id") == pod_event,
                    min(settings.convergence_timeout_s, 20.0), pod_socket_mark,
                    report.event_accepted_at_ns[pod_event])
                if photo_number == 0:
                    premature_event = await _send_driver_event(driver, report, {
                        "event_type": "delivery.completed", "current_route_id": route_id,
                        "order_id": order_id, "latitude": stop["latitude"], "longitude": stop["longitude"],
                    })
                    try:
                        await _wait_for_driver_receipt(driver, report, premature_event, settings.convergence_timeout_s, settings.poll_initial_s, settings.poll_max_s)
                    except AssertionError as exc:
                        report.check(f"completion-requires-two-photos-{index}", "At least two" in str(exc), "One photo must not permit delivery completion.")
                    else:
                        report.check(f"completion-requires-two-photos-{index}", False, "Delivery completed with fewer than two proof photos.")
            proof = await driver.json("GET", f"/driver/routes/{route_id}/stops/{order_id}/proof", expected=200)
            report.require(f"pod-minimum-count-{index}", proof.get("photo_count", 0) >= 2 and proof.get("ready_to_complete") is True,
                           "At least two proof records were persisted before completion.")
            report.finish_phase(f"pod_upload_and_persistence_{index}", pod_started)

            terminal_socket_mark = len(socket.messages)
            terminal_event = await _send_driver_event(driver, report, {
                "event_type": "delivery.completed", "current_route_id": route_id,
                "order_id": order_id, "latitude": stop["latitude"], "longitude": stop["longitude"],
            })
            await _wait_for_driver_receipt(driver, report, terminal_event, settings.convergence_timeout_s, settings.poll_initial_s, settings.poll_max_s)
            await _wait_ws(socket, report, f"terminal-websocket-delta-{index}",
                lambda message: message.get("type") in {"route.progress", "route.completed"} and message.get("route_id") == route_id,
                min(settings.convergence_timeout_s, 20.0), terminal_socket_mark,
                report.event_accepted_at_ns[terminal_event])
            _, delivered_visibility_ms = await _wait_for_order_status(customer, customer_me["user_id"], order_id, "delivered", settings)
            report.phases[f"completion_to_customer_visibility_{index}"] = round(delivered_visibility_ms, 3)
            tracking = await customer.json("GET", f"/api/track/{order_test_data['tracking_token']}", expected=200)
            report.check(f"customer-tracking-delivered-{index}", tracking.get("status") == "Delivered", "Public tracking reflects the delivered status.")
            report.finish_phase(f"otp_to_delivery_{index}", stop_started)

        if failed_order_id:
            retry = await dispatcher.request("POST", "/api/control-tower/dispatch/optimize", json_body={
                "warehouse_id": warehouse_id, "order_ids": [failed_order_id],
                "vehicle_ids": [vehicle_id],
                "shift_start": datetime.now(timezone.utc).isoformat(),
                "shift_end": (datetime.now(timezone.utc) + timedelta(hours=settings.shift_duration_hours)).isoformat(),
            })
            report.check("failed-order-redispatch-rejected", retry.status_code == 409,
                         f"Current dispatch API rejected attempt_failed order with HTTP {retry.status_code} (expected 409 because it accepts pending orders only).")
            report.capability_gaps.append("No public operation returns an attempt_failed order to pending or creates a retry route; a delivery retry workflow needs a product/API decision.")

        final_driver = await driver.json("GET", "/driver/profile", expected=200)
        history = await driver.json("GET", "/driver/history?offset=0&limit=20", expected=200)
        final_route = await driver.json("GET", f"/driver/routes/{route_id}", expected=200)
        report.check("driver-released-after-route", final_driver.get("status") == "available", "Driver returns to available after the final stop.")
        report.check("driver-history", any(row.get("route_id") == route_id for row in history.get("items", [])), "Completed route appears in driver history.")
        report.check("route-final-state", final_route.get("status") == "completed" and
                     all(stop.get("status") in {"delivered", "failed"} for stop in final_route.get("stops", [])),
                     "Route and every stop have terminal persisted states.")
        offline = await driver.json("POST", "/driver/availability", json_body={"status": "offline"}, expected=200)
        report.check("driver-goes-offline", offline.get("status") == "offline", "Available driver can go offline after route completion.")
        available = await driver.json("POST", "/driver/availability", json_body={"status": "available"}, expected=200)
        report.check("driver-back-online", available.get("status") == "available", "Driver availability is restored for later test runs.")
        report.check("route-completed-websocket", await socket.wait_for(
            lambda message: message.get("type") == "route.completed" and message.get("route_id") == route_id,
            min(settings.convergence_timeout_s, 20.0),
        ) is not None, "Control Tower broadcast route completion.")
    finally:
        if socket:
            await socket.close()
        for client in clients:
            await client.close()


async def run_smoke(settings: Settings, report: Report) -> None:
    await preflight(settings, report)
    client = ApiClient(settings.core_api_url, settings.public_origin, settings.request_timeout_s, report.timings, "unauthenticated")
    try:
        unauthorized = await client.request("GET", "/driver/dashboard")
        report.check("unauthenticated-driver-denied", unauthorized.status_code == 401,
                     f"Expected 401 for driver dashboard, got HTTP {unauthorized.status_code}.")
        tracking = await client.request("GET", "/api/track/INVALID000", expected=404)
        report.check("tracking-invalid-code-hidden", tracking.status_code == 404, "Invalid public tracking code returns 404.")
    finally:
        await client.close()


async def _run(args: argparse.Namespace) -> int:
    if args.core_url:
        os.environ["E2E_CORE_API_URL"] = args.core_url
    try:
        settings = Settings.from_environment()
    except (ValueError, KeyError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    run_id = uuid.uuid4().hex
    report = Report(args.scenario, run_id)
    target = urlsplit(settings.core_api_url)
    safe_target = f"{target.scheme}://{target.netloc}{target.path}".rstrip("/")
    try:
        if args.scenario == "preflight":
            await preflight(settings, report)
        elif args.scenario == "smoke":
            await run_smoke(settings, report)
        elif args.scenario == "resilience":
            await run_full(settings, report, inject_failed_delivery=True)
        else:
            await run_full(settings, report)
        report.outcome = "passed" if all(row["passed"] for row in report.checks) else "failed"
    except Exception as exc:
        report.check("scenario-execution", False, f"{type(exc).__name__}: {exc}")
        report.outcome = "failed"
    finally:
        output_dir = Path(args.report_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        report_path = output_dir / f"run-{run_id[:12]}.json"
        report_path.write_text(json.dumps(report.as_dict(safe_target), indent=2), encoding="utf-8")

    passed = sum(1 for row in report.checks if row["passed"])
    failed = len(report.checks) - passed
    print(f"Scenario: {report.scenario} | Outcome: {report.outcome} | Checks: {passed} passed, {failed} failed")
    print(f"Target: {safe_target}")
    print(f"Report: {report_path.resolve()}")
    for item in report.checks:
        print(f"{'PASS' if item['passed'] else 'FAIL'} {item['name']}: {item['detail']}")
    return 0 if report.outcome == "passed" else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Black-box E2E simulator for the last-mile delivery platform.")
    parser.add_argument("--scenario", choices=("preflight", "smoke", "full", "resilience"), default="preflight")
    parser.add_argument("--core-url", help="Core API URL override; otherwise E2E_CORE_API_URL is required.")
    parser.add_argument("--report-dir", default="tests/e2e_simulator/reports")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
