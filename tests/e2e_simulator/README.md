# Black-box delivery simulator

This runner exercises the deployed application through HTTP and the Core API WebSocket proxy. It does not import service code, connect to Postgres or Redis, access MinIO directly, or load repository `.env` files.

## Scenarios

- `preflight`: Core API liveness/readiness and OpenAPI checks; optional direct Control Tower and Driver Gateway health checks.
- `smoke`: preflight plus unauthenticated access checks.
- `full`: a mutating customer → merchant → dispatcher → driver delivery, including multi-stop route assignment, idempotent order replay, wrong OTP rejection, proof-of-delivery checks, persisted final status, customer tracking, and Control Tower WebSocket observations.
- `resilience`: same setup, with one stop marked recipient-unavailable while the other completes; verifies the failure state and probes whether the current API can redispatch the failed order.

The full run uses existing test accounts. It does not provision or delete users, warehouses, vehicles, or drivers. Orders are durable records; there is no public cleanup API, so the run intentionally retains them for investigation. Use only a dedicated testing environment and test addresses/phone numbers.

Order creation can send the delivery code to the customer email when SMTP is configured. A full run therefore requires `E2E_CONFIRM_DELIVERY_EMAIL=true` and must use a dedicated test mailbox. The OTP itself is never printed or written to the JSON report.

## Configuration

The runner reads process environment variables only. It does not call `load_dotenv()`.

Required for `preflight`:

- `E2E_CORE_API_URL`

Optional health targets:

- `E2E_CONTROL_TOWER_URL`
- `E2E_DRIVER_GATEWAY_URL`

Required for `full`:

- `E2E_ENVIRONMENT=testing`
- `E2E_ALLOW_MUTATIONS=true`
- One login identifier and password per actor: `E2E_CUSTOMER_EMAIL` or `E2E_CUSTOMER_PHONE`, plus `E2E_CUSTOMER_PASSWORD`; likewise `E2E_MERCHANT_*`, `E2E_DISPATCHER_*`, `E2E_FLEET_MANAGER_*`, and `E2E_DRIVER_*`.
- `E2E_DELIVERY_ADDRESSES_JSON`: at least two distinct, geocodable test addresses that resolve to the same active warehouse.
- `E2E_RECIPIENT_PHONE`: a test phone in E.164 format; this becomes visible to the assigned driver.
- `E2E_PARCEL_WEIGHT_KG`, `E2E_PARCEL_VOLUME_M3`: positive test parcel dimensions accepted by the active fleet.
- `E2E_CONFIRM_DELIVERY_EMAIL=true` when the configured customer account has an email address; order creation may send the delivery code to that address if SMTP is enabled. Use only a dedicated test mailbox.

Optional timing controls:

- `E2E_REQUEST_TIMEOUT_SECONDS` (default 15)
- `E2E_CONVERGENCE_TIMEOUT_SECONDS` (default 120)
- `E2E_POLL_INITIAL_SECONDS` (default 0.25)
- `E2E_POLL_MAX_SECONDS` (default 2)
- `E2E_SHIFT_DURATION_HOURS` (default 8)
- `E2E_PUBLIC_ORIGIN` if the public browser origin differs from the API URL.

No absolute API latency SLO is assumed. The report includes min/mean/p50/p95/max latency by endpoint and phase convergence times. Request timeout and convergence timeout are hard failure limits; performance thresholds remain observational until the platform defines SLOs.

## Run

Install the isolated simulator dependencies from this directory's `requirements.txt`, then run from the repository root:

```powershell
python -m tests.e2e_simulator.main --scenario preflight
python -m tests.e2e_simulator.main --scenario smoke
python -m tests.e2e_simulator.main --scenario full
python -m tests.e2e_simulator.main --scenario resilience
```

Each invocation prints check results and writes a sanitized JSON report to `tests/e2e_simulator/reports/`. Reports are ignored by Git. Never pass real customer data or production credentials.

## Scope limits

- Routing Worker has no HTTP health endpoint; dispatch and event convergence exercise it through public behavior.
- No application API reads back MinIO objects; the runner verifies the Gateway response and persisted POD metadata/photo count, not the underlying object bytes.
- The mobile browser's IndexedDB offline queue is not exercised by this API runner. That requires browser automation against the driver UI.
- There is no public per-dispatch-job status endpoint. The runner correlates the submitted request with route visibility and the Control Tower `dispatch.completed` WebSocket event.
- Delivery codes are Redis-backed and intentionally do not expire before completion; an OTP-expiry scenario would contradict the current contract.

## Current source-review findings to verify at runtime

- Core API's driver proxy forwards cookie, authorization, and content type to Driver Gateway, but not `Origin`/`Referer`. Gateway's POD authorization call forwards those headers to Core API, where `require_same_origin` requires one. The current path is therefore likely to return 403 at POD authorization. The full scenario intentionally uses the real proxy path so this becomes a captured failure; fix header propagation in the application and rerun before treating POD as integrated.
- Pickup events carry `scanned_order_ids`; Control Tower's checkpoint consumer/manager requires a single `order_id`. Routing Worker can persist pickup while Control Tower drops the event, so pickup may be correct in the driver API and missing from the live fleet WebSocket. The full scenario checks both channels separately.
- Customer idempotency is checked after address geocoding, so a replay still incurs Nominatim latency and traffic. The idempotency timing sample should make this visible.
- Merchant handoff and order creation commit their database transaction before publishing to Redis Streams; publish errors are logged while the HTTP operation still reports success. The simulator waits for downstream state convergence to expose a lost event, but the platform currently lacks a transactional outbox/reconciliation API.
