# API Contracts

This document separates **implemented endpoints** from **planned processing behavior**. Paths below are the paths declared by the service applications; a stub response is not evidence that the underlying workflow is implemented. Request and response fields are defined by the route's Pydantic models where present.

## 1. Core API

### Public pages

| Method | Path | Access | Result |
| --- | --- | --- | --- |
| GET | `/` | Public | Home HTML |
| GET | `/login` | Public | Login HTML |
| GET | `/register` | Public | Registration HTML |
| GET | `/reset-password` | Public | Password-reset HTML |
| GET | `/track` | Public | Tracking HTML; no authentication |

### Authentication

| Method | Path | Access | Contract |
| --- | --- | --- | --- |
| POST | `/auth/register/customer` | Public | `RegisterRequest`; creates customer and returns `201 {"redirect_to":"/login"}` without setting cookies. |
| POST | `/auth/register/driver` | Public | `RegisterRequest`; creates driver and returns `201 {"redirect_to":"/login"}` without setting cookies. |
| POST | `/auth/login` | Public | `LoginRequest`; on success sets httpOnly access and refresh cookies and returns `user_id`, `roles`, and `redirect_to`. Invalid credentials share one error response. |
| POST | `/auth/logout` | Public | Clears auth cookies; returns a success detail. |
| POST | `/auth/refresh` | Refresh cookie | Rotates the refresh token and sets cookies. A recently rotated token may be replayed within 30 seconds to recover from concurrent refreshes. Inactive/locked users and revoked tokens outside that grace window return `401`; a revoked token outside the grace window revokes that user's sessions. |
| POST | `/auth/forgot-password` | Public | `ForgotPasswordRequest`; returns `200` with the same non-enumerating message for unknown accounts and email-cooldown requests. |
| POST | `/auth/reset-password` | Public | `ResetPasswordRequest`; consumes the reset token, updates the password, and revokes sessions. |
| GET | `/auth/me` | Access cookie or Bearer token | Returns user identity, roles, redirect path, and nullable driver status. |

Registration/login field schemas are in `services/core_api/app/auth/schemas.py`. Tokens are transported in httpOnly cookies, not returned in JSON: `access_token` is scoped to `/` for 15 minutes and `refresh_token` to `/auth` for 30 days; both use SameSite=Lax and the configured Secure flag. Login redirect selection is role-prioritized: admin, dispatcher, fleet manager, merchant, driver, customer. Customers land at `/users/{user_id}`; `/track` remains public. Roles without a configured destination are rejected. Registration creates the account but does not sign the user in. Password hashing and verification use worker threads; three failed logins lock an account for five minutes.

Forgot-password requests use a per-user 60-second Redis email cooldown. Admin send-reset and resend-invite use the same cooldown and return `429` with `Retry-After` when limited. Password reset revokes existing refresh sessions.

### Public parcel tracking

| Method | Path | Access | Contract |
| --- | --- | --- | --- |
| GET | `/api/track/{code}` | Public; 30 requests/minute/IP | Returns tracking status, tone, ETA text, milestone steps, and customer-safe order details. Invalid and unknown codes share a 404 response. |

### Orders and minimal staff endpoints

| Method | Path | Access | Current behavior |
| --- | --- | --- | --- |
| POST | `/orders/` | Unauthenticated integration/guest order | Accepts `seller_id`, recipient name/phone, delivery address, weight/volume, and an optional paired delivery window. Requires an active seller; geocodes through configured Nominatim; writes an unclaimed `placed` order with `warehouse_id = null` and its initial event in one transaction; then publishes `order.created`. It has no customer idempotency key or customer rate limit. |
| GET | `/staff/orders` | No route-level auth dependency | Returns an empty array. Database listing is TODO. |
| POST | `/staff/orders/{order_id}/unstick` | No route-level auth dependency | Returns `{order_id, status: "reset"}`. Reset and republish are TODO. |

These route dependencies are the current code contract. Do not infer authorization that is not attached in code.

### Customer API and pages

`/api/users/{user_id}/...` requires an active, unlocked customer whose ID matches the authenticated token and the URL. Mismatches, admins without the customer role, and unknown resources return `404`. Responses use `Cache-Control: no-store`. `GET /api/users/{user_id}` returns active/past/all counts and up to five recent active orders. `GET /api/users/{user_id}/orders` returns a filtered, cursor-paginated order list; filters are `tab` (`active`, `past`, `all`), `status`, `seller`, `q`, `from`, `to`, `cursor`, and `limit`. Its first page also includes counts and sellers. `GET /api/users/{user_id}/orders/{order_id}` returns the customer's order, seller, event history, and timeline. `GET /api/users/{user_id}/request/address?lat=&lng=` reverse-geocodes through configured Nominatim and returns `{address, lat, lng}`; `GET /api/users/{user_id}/request/sellers` lists active sellers that have at least one active merchant member with the merchant role.

`POST /api/users/{user_id}/request` accepts seller, recipient name/phone, delivery address, weight/volume, and an optional paired delivery window. It requires `Idempotency-Key`, is limited to 10 requests per hour per customer, and returns 201 for a new order or 200 for an idempotent replay. The customer identity comes from the authenticated user, never the request body. Creation geocodes before the transaction, then writes a `placed` order with `warehouse_id = null` and its initial event atomically; after commit it publishes `order.created`. Warehouse assignment occurs during the merchant's later handoff. `POST /api/users/{user_id}/orders/claim` claims an unclaimed order by tracking code and recipient phone, is limited to five attempts per 10 minutes, and uses the CSRF dependency.

Customer HTML routes are `/users/{user_id}` (overview), `/users/{user_id}/orders` (list), `/users/{user_id}/orders/{order_id}` (detail), and `/users/{user_id}/request` (request form). Each file is separately served through the customer gate; assets under `/users/assets/*` are also gated. The request page renders seller selection, recipient and parcel fields, optional delivery windows, draft persistence, location-based address lookup, validation, and submission in its JavaScript module.

### Admin API

All entries below use the `/api/admin` prefix. The parent router applies `require_admin` and `csrf_check`; CSRF validation is intended to enforce unsafe-method requests only. JSON shapes are the route response models. List endpoints use their declared filter, sort, pagination, or cursor query parameters.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/admin/me` | Current admin identity and app timezone. |
| GET | `/api/admin/overview` | Operational overview KPIs and summary lists. |
| GET | `/api/admin/drivers` | Search, filter, sort, paginate, and count drivers. |
| GET | `/api/admin/drivers/{user_id}` | Driver details. |
| POST | `/api/admin/drivers/{user_id}/verify` | Verify a driver. |
| POST | `/api/admin/drivers/{user_id}/reject` | Reject a driver. |
| POST | `/api/admin/drivers/bulk` | Bulk driver action. |
| GET | `/api/admin/users` | Search/filter/sort/paginate users. |
| GET | `/api/admin/users/{user_id}` | User details. |
| POST | `/api/admin/users` | Create/invite a user. |
| POST | `/api/admin/users/{user_id}/deactivate` | Deactivate a user. |
| POST | `/api/admin/users/{user_id}/reactivate` | Reactivate a user. |
| POST | `/api/admin/users/{user_id}/unlock` | Unlock a user account. |
| POST | `/api/admin/users/{user_id}/revoke-sessions` | Revoke user sessions. |
| POST | `/api/admin/users/{user_id}/send-reset` | Send a password-reset flow. |
| POST | `/api/admin/users/{user_id}/resend-invite` | Resend an invitation. |
| POST | `/api/admin/users/{user_id}/roles` | Assign a role. |
| POST | `/api/admin/users/{user_id}/roles/{role}/revoke` | Revoke a role. |
| GET | `/api/admin/merchants` | Search/filter/sort/paginate merchants. |
| GET | `/api/admin/merchants/{merchant_id}` | Merchant details. |
| POST | `/api/admin/merchants` | Create a merchant. |
| PATCH | `/api/admin/merchants/{merchant_id}` | Update merchant fields. |
| POST | `/api/admin/merchants/{merchant_id}/deactivate` | Deactivate a merchant. |
| POST | `/api/admin/merchants/{merchant_id}/reactivate` | Reactivate a merchant. |
| GET | `/api/admin/warehouses` | Search/filter/sort/paginate warehouses. |
| GET | `/api/admin/warehouses/{warehouse_id}` | Warehouse details. |
| POST | `/api/admin/warehouses` | Create a warehouse. |
| PATCH | `/api/admin/warehouses/{warehouse_id}` | Update warehouse fields. |
| POST | `/api/admin/warehouses/{warehouse_id}/deactivate` | Deactivate a warehouse. |
| POST | `/api/admin/warehouses/{warehouse_id}/reactivate` | Reactivate a warehouse. |
| POST | `/api/admin/warehouses/{warehouse_id}/staff` | Assign warehouse staff. |
| DELETE | `/api/admin/warehouses/{warehouse_id}/staff/{user_id}` | Remove warehouse staff assignment. |
| PATCH | `/api/admin/drivers/{user_id}/home-warehouse` | Admin assigns or clears the driver's active home warehouse; assignment is blocked while the driver has an active route. |
| GET | `/api/admin/orders` | Cursor-paginated order search with filters. |
| GET | `/api/admin/orders/counts` | Order counts. |
| GET | `/api/admin/orders/{tracking_token}` | Order detail by tracking token. |
| GET | `/api/admin/activity/filters` | Available audit activity filter values. |
| GET | `/api/admin/activity` | Cursor-paginated audit activity. |

Admin page URLs are `GET /admin`, `/admin/drivers`, `/admin/users`, `/admin/merchants`, `/admin/warehouses`, `/admin/orders`, and `/admin/activity`. They are HTML panel routes, not API endpoints. Panel pages and `/admin/assets/*` are admin-gated; anonymous requests redirect to `/login?next=<requested-path>`, and authenticated users lacking the required role receive plain `403 Access denied`. Unknown admin page names return `404`. Admin user send-reset and resend-invite endpoints return `429` with `Retry-After` during their 60-second per-user email cooldown.

### Health endpoints

| Method | Path | Meaning |
| --- | --- | --- |
| GET | `/health` | Lightweight Core API liveness. |
| GET | `/health/live` | Process liveness only. |
| GET | `/health/ready` | Checks Core API Postgres and Redis dependencies; returns `503` when either check fails. |

## 2. Control Tower API

| Method | Path | Access | Current behavior |
| --- | --- | --- | --- |
| WebSocket | `/api/control-tower/ws/fleet` | `fleet_manager`, `dispatcher`, or `admin` access-token cookie | Same-origin Core API proxy to Control Tower's internal `/ws/fleet`; sends an initial `snapshot`, then driver, route, stale-state, progress, completion, rescue, and dispatch-result deltas. |
| POST | `/rescue/{route_id}` | `dispatcher` or `admin` access-token cookie + same-origin request | Acquires a 60-second Redis duplicate-request lock for an active route and publishes `route.rescue_requested` to `route_stream`; returns `202`, `404` for inactive routes, or `409` when a request is already pending. Fleet managers are read-only. |
| GET | `/health/live` | Public | Process liveness. |
| GET | `/health/ready` | Public | Checks Redis and reports readiness of both stream consumers and the stale-state monitor. |

The Fleet Manager page is served by Core API at `/fleet-manager` and the Dispatcher page at `/dispatcher`; both use the same login and access-token cookie. Browser WebSocket and rescue traffic stays on Core API origin; Core API forwards the short-lived cookie server-to-server to the Control Tower service configured through `CONTROL_TOWER_WS_URL`. `websockets==12.0` is required by Core API for the WebSocket proxy. Control Tower reads and writes Redis only; it does not access Postgres.

`route_stream` is the shared route contract. `route.published` carries a monotonically increasing route `version`, `vehicle_id`, `vehicle_registration`, `driver_id`, `driver_name`, and ordered remaining `stops` (`order_id`, `sequence`, `lat`, `lng`, optional `eta`). Rescue requests use the `event_type: route.rescue_requested` envelope on that stream. Control Tower consumes valid route snapshots and all driver telemetry, storing hot state in Redis hashes and broadcasting WebSocket deltas. Routing Worker handles dispatcher optimization and route rescue/re-planning. Terminal delivery-event persistence is not implemented because the authoritative attempt and idempotency schema is absent.

Core API owns `GET /api/control-tower/snapshot`, the authenticated, read-only Postgres projection used by the Fleet Manager dashboard. It supports fleet_manager/dispatcher/admin roles; non-admin users are scoped through `warehouse_staff`. The response contains warehouse order counts, the driver/vehicle roster, active route stops and capacities, dispatch queue, order-status totals, and deliveries today in the configured business timezone. It returns no recipient contact/address data. Control Tower merges this durable snapshot with Redis live state in the browser; it does not query Postgres.

`POST /api/control-tower/dispatch/optimize` is dispatcher/admin-only. It validates a pending warehouse order batch, active vehicles with available drivers whose `home_warehouse_id` matches the selected warehouse, warehouse scope, and an explicit timezone-aware shift window, then publishes `dispatch.optimize_requested` to `orders_stream`; it does not write routes. Routing Worker repeats these eligibility checks, uses OSRM driving duration/distance matrices and VROOM multidimensional weight/volume capacity and order time windows. Weight and volume are converted from persisted kg/m³ to conservative integer grams/cm³ for VROOM. Each stop currently receives 180 seconds of service time, configurable through `DEFAULT_STOP_SERVICE_SECONDS`; this is an initial planning estimate for doorstep handoff and should be calibrated from observed delivery durations. The worker persists route/stop/order changes, then publishes `route.published` and a `dispatch.optimize_completed` result. Unassigned orders remain pending and are listed in that result. Since `vehicles` has no per-type routing-profile mapping, the current optimizer uses the configured OSRM driving profile (`car`) for every vehicle and uses vehicle type only as VROOM descriptive metadata. Existing drivers remain unassigned in the additive schema migration; administrators must assign an active home warehouse before they can be selected for dispatch.

`POST /api/control-tower/rescue/{route_id}` is a same-origin Core API proxy to Control Tower. The rescue action is exposed only to dispatcher/admin; fleet managers have read-only views. The dispatcher supplies the remaining shift end. Control Tower acquires a Redis duplicate-request lock, then Routing Worker uses the current driver GPS point and the affected route's remaining pending stops to replan with OSRM/VROOM, ending at the route warehouse. If Redis marks the next pending order as arrived, the worker pins it at the front of the route and optimizes only later stops; its parcel dimensions are reserved against capacity until that stop is delivered. Inconsistent arrived-stop or route state is rejected. A successful rescue transaction increments the route version and publishes `route.published`; failed/stale rescues emit `route.rescue_failed` so Control Tower can release its lock and notify the dispatcher. A fresh driver location is required. If publication fails after the transaction commits, the command remains pending; redelivery reconstructs the committed route snapshot by version. Rescue uses the same conservative grams/cm³ capacity conversion, order time windows, and configured 180-second default stop service time as initial dispatch.

The current schema has no `processed_event` or `delivery_attempt` table. Routing Worker's terminal-event consumer is intentionally not started until those authoritative DDL contracts exist. Likewise, merchant `sent` and warehouse-received `pending` remain distinct statuses; the schema has no warehouse-staff role and the repository has no receipt endpoint yet. These lifecycle steps are not implied by route optimization.

## 3. Driver Gateway API

| Method | Path | Access | Current behavior |
| --- | --- | --- | --- |
| POST | `/driver/events` | Driver client; Bearer HS256 JWT with `driver` role | Validates driver event payloads and appends them to `driver_events_stream`; driver identity comes from the token. Includes `route.started` when a driver starts an assigned route (`out_for_delivery`). |
| GET | `/health/live` | Public | Process liveness. |
| GET | `/health/ready` | Public | Currently returns a static ready response; Redis and MinIO are not checked yet. |

In the unified app, Driver Gateway is mounted at `/driver`; its child API route is therefore `/driver/driver/events` there. When run as its own service, the route is `/driver/events`.

## 4. Unified application status endpoints

These routes belong to `services/app.py`, not to the service-local APIs.

| Method | Path | Meaning |
| --- | --- | --- |
| GET | `/status` | Service status HTML page. |
| GET | `/status/data` | One current snapshot of mounted services, background tasks, Postgres, and Redis. No automatic repeated polling is required. |
| GET | `/health` | Lightweight process liveness. |
| GET | `/health/live` | Process liveness. |
| GET | `/health/ready` | Unified-app response; not the Core API's dependency-verified readiness check. |

## 5. Planned processing contracts (not yet operational)

The architecture intends the following flow; these are implementation targets, not a promise that current endpoints complete the work:

1. `POST /orders/` and `POST /api/users/{user_id}/request` validate order data, geocode the delivery address, persist a `placed` order with no warehouse and its initial `order_events` row, then publish `order.created` to `orders_stream`. The merchant handoff selects the nearest active warehouse by customer drop-off location and publishes `order.sent`; the Routing Worker consumer must process that handoff before route planning.
2. The intended merchant handoff flow requires Routing Worker to consume `order.sent`, record warehouse receipt, and make eligible orders available to dispatch. This step is not implemented: the current `orders_stream` consumer acknowledges non-dispatch events without advancing their order state. Dispatcher-selected batches are a separate working path: the worker obtains travel costs from OSRM, sends capacity/time-window input to VROOM, persists routes/stops/order transitions, publishes route updates, and acknowledges the dispatch command after database commit and publication.
3. Driver Gateway authenticates the driver and publishes validated location, arrival, completion, failure, and `route.started` events to `driver_events_stream`. `route.published` includes `driver_name` and `vehicle_registration`. A failed delivery leaves the order at `attempt_failed` until a dispatcher manually re-queues it.
4. Control Tower consumes live driver events into Redis Hash state and broadcasts changed state to `/ws/fleet` clients. Rescue requests should ask Routing Worker to re-solve only the affected vehicle's remaining stops.
5. Routing Worker persists terminal delivery attempts and order state with `processed_event` idempotency before acknowledging terminal events.

Shared status and event enum definitions are in `db_models/models.py` and `streaming/schemas/`; `schema.sql` is authoritative for database types and constraints.

## 6. Merchant portal

The merchant portal uses the same Core API access-token cookie and login redirect as other role panels. Merchant identity is resolved from `merchant_members`; clients never send a merchant ID. Mutations require the same Origin/Referer and JSON checks used by Admin APIs.

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/api/merchant/me` | Current merchant user and company context. |
| GET/PATCH | `/api/merchant/company` | Read contact profile; owners may update contact email/phone only. |
| GET | `/api/merchant/dashboard` | Counts scoped to the current merchant. |
| GET | `/api/merchant/orders` | Merchant-scoped, keyset-paginated orders; supports comma-separated status, exact tracking token or recipient prefix, and time bounds. |
| GET | `/api/merchant/orders/{order_id}` | Merchant-scoped order detail and status timeline. |
| POST | `/api/merchant/orders/{order_id}/send` | Confirms parcel dimensions, chooses the nearest active warehouse by PostGIS geography KNN, records `placed → sent` and publishes `order.sent`. |
| POST | `/api/merchant/orders/{order_id}/reject` | Requires a reason and records `placed → cancelled`. |
| POST | `/api/merchant/orders/bulk-send` | Sends up to 50 orders sequentially with independent per-order outcomes. |
| POST | `/api/merchant/orders/labels` | Returns printable label data only for sent orders; other requested IDs are reported as skipped. |
| GET | `/api/merchant/notifications` | Current user's merchant notifications. |
| GET | `/api/merchant/notifications/unread-count` | Current user's unread count. |
| POST | `/api/merchant/notifications/read` | Marks selected or all current-user notifications read. |
| GET | `/api/merchant/team` | Lists users scoped to the current merchant. |
| POST/PATCH/DELETE | `/api/merchant/team...` | Owner-only member invite, role update, and deactivation. Invites use shared password-reset token flows. |
| POST | `/api/merchant/team/{user_id}/setup-link` | Owner-only one-time setup-link regeneration. |
| GET | `/api/public/merchants` | Active merchant directory for customer order creation; prefix search, 60-second cache, 60 requests/minute/IP. |

`order.sent` is a Core API handoff event carrying the selected warehouse, delivery point, delivery window and confirmed parcel dimensions. Routing Worker does not yet process this handoff or progress warehouse receipt to `pending`; its consumer currently acknowledges non-dispatch events and only runs explicitly selected dispatcher batches. The merchant API does not write to Postgres from Control Tower or Driver Gateway.

All merchant reads are scoped through the authenticated user's unique merchant membership; clients do not provide a merchant ID. Every merchant API route enforces active user/company checks. Owners alone may edit company contact details or mutate team membership. Order events create in-app notifications transactionally through the Postgres trigger. Labels are generated in the browser from the API's absolute tracking URL using a committed MIT QR library.
