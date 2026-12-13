# API inventory used by the E2E simulator

The inventory reflects the current repository routes. Authentication uses the single Core API login and HttpOnly access cookie. Mutating Core API requests include the configured `Origin` and JSON content type where applicable to satisfy CSRF checks.

| Service / actor | Interface | Auth / behavior | Simulator coverage |
|---|---|---|---|
| Core API | `GET /health/live`, `GET /health/ready`, `GET /openapi.json` | Public; readiness checks dependencies | Preflight |
| Core API / all users | `POST /auth/login`, `GET /auth/me`, `POST /auth/logout` | Unified roles; login cookie; simulator logs in test actors | Full |
| Core API / customer | `GET /api/users/{user_id}/request/sellers`; `POST /api/users/{user_id}/request` | Customer self; create requires CSRF and `Idempotency-Key`; returns delivery code to owner | Full |
| Core API / customer | `GET /api/users/{user_id}/orders/{order_id}`; `GET /api/users/{user_id}/orders` | Customer self; detail includes code until delivery completes | Full final-state and order checks |
| Core API / merchant | `GET /merchant/me`; `GET /merchant/orders/{order_id}`; `POST /merchant/orders/{order_id}/send` | Merchant member; parcel confirmation required for handoff | Full |
| Core API / public tracking | `GET /api/track/{10-uppercase-letter-code}` | Public, 30 requests/minute/IP | Full final-state check; smoke invalid code |
| Core API / dispatcher | `GET /api/control-tower/snapshot`; `POST /api/control-tower/dispatch/optimize` | Dispatcher/admin; warehouse-scoped; CSRF; dispatch is asynchronous | Full |
| Core API / fleet manager | `GET /api/control-tower/snapshot`; WebSocket `/api/control-tower/ws/fleet` | Fleet manager/dispatcher/admin for view; fleet manager cannot dispatch | Full |
| Core API / driver | `GET /driver/profile`, `/driver/dashboard`, `/driver/history`; `GET /driver/routes/{route_id}`; `POST /driver/routes/{route_id}/accept` | Driver role and route ownership | Full |
| Core API → Driver Gateway | `POST /driver/events`; `POST /driver/pod` | Same-origin Core proxy; Gateway validates JWT, writes Redis Stream / MinIO; no Gateway DB access | Full |
| Core API / driver execution | `GET /driver/events/status`; `GET /driver/routes/{route_id}/stops/{order_id}/proof`; `POST .../verify-otp` | Driver role and assigned route; receipts reflect asynchronous worker processing | Full |
| Driver Gateway | `GET /health/live`, `GET /health/ready` | Public readiness probe; ready checks Redis and MinIO | Optional preflight |
| Control Tower | `GET /health/live`, `GET /health/ready` | Public readiness probe; ready checks Redis consumers | Optional preflight |
| Control Tower | WebSocket `/ws/fleet`; `POST /rescue/{route_id}` | WebSocket role/origin checks; rescue dispatcher/admin only | Fleet WebSocket through Core; rescue excluded from happy path |
| Routing Worker | No HTTP API | Consumes order/driver streams; persists route and terminal delivery state | Verified indirectly by route and event convergence |

Endpoints deliberately excluded from default E2E mutations: admin infrastructure creation, driver approval/rejection, warehouse staffing, merchant team changes, route rescue, and guest order creation. Those require separate isolated scenarios and/or can alter shared test fixtures. The legacy `/staff/orders/{id}/unstick` route is a stub and is not treated as a working control API.

## Expected state transitions

Customer order: `placed` → merchant handoff `sent` → Routing Worker ingestion `pending` → dispatch `assigned` → driver pickup `out_for_delivery` → terminal `delivered`.

Driver route: `planned` → driver accept `in_progress` → pickup checkpoint → ordered stop arrival/OTP/POD → `completed`; the driver returns to `available` when all stops are terminal.

Redis Streams are asynchronous and at-least-once. The simulator therefore measures request acceptance separately from durable/API-visible convergence and never assumes a `202` response means processing completed.
