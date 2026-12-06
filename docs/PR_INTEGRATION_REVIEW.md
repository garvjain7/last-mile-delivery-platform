# PR Integration Review

Reviewed 2026-12-03 against the fetched heads of PRs #11, #12, and #13. No database migrations or tests were run. The local integration branch is `integrations/merge-pr`, based on `origin/develop` at `6fe3198`.

## Read-only database check

The configured `.env` connection resolves to database `lastmile_india`, Neon branch ID `br-muddy-band-aonfzjfc`, PostgreSQL 18.7. The Git remotes do not contain a `production-data-testing` ref, and the configured endpoint alone does not reveal its human-readable Neon branch label; confirm that this branch ID is the requested Neon branch if that distinction matters.

Catalog inspection was completed inside an explicit `BEGIN READ ONLY` transaction (`transaction_read_only=on`). It found both `driver_earnings` (new `entry_type` shape; 8 rows) and `driver_earnings_legacy` (old `status` shape; 10 rows), plus both finance enums. `processed_events.driver_id` and `processed_events.status` are nullable, matching the PR schema. No migration ledger table was found, so the catalog proves the resulting state, not which file order produced it. No database writes were issued.

## Branch and PR state

| Ref | Target | Head | Local branch state |
|---|---|---|---|
| PR #11 — Publish to harsh241104 | `develop` | `ac2c88f` | Trial merge was clean; aborted after review, no merge commit |
| PR #12 — Control Tower Module | `feat/core-api` | `197d62f` | Not applied |
| PR #13 — Feat/routing and optimization | `develop` | `28b3a56` | Not applied; GitHub reports non-mergeable |

Local `develop` is 13 commits behind `origin/develop`; local `feat/core-api` matches its remote. The previous checkout, `feature/my-new-branch`, is a separate history from these PR heads. Its pre-existing staged, unstaged, and untracked work is preserved in `stash@{0}` and was not included in the integration branch.

## Change inventory by architecture layer

### PR #11 — 114 files, about 14.4k insertions

- **Database and migrations:** `schema.sql`, ORM models, five SQL migrations, driver seed/demo SQL, and database inspection scripts. Adds event receipts, POD and scan records, delivery outcomes, and driver earnings/payment tables.
- **API:** Core API driver profile, vehicle, route, event-status, payment, and earnings endpoints; Driver Gateway proxy and POD ingestion; staff/admin updates.
- **State and event processing:** Routing Worker route planner and two consumer groups; Redis stream schemas/client; idempotent event persistence and earnings ledger.
- **Config/deployment:** Render, process, Docker, MinIO, dependencies, and environment documentation.
- **UI:** Driver PWA, offline storage/outbox, POD, scanner, route, profile, and earnings modules.
- **Tests/docs:** backend, gateway, routing, driver-app and end-to-end tests plus operating docs.

### PR #12 — 110 files, about 19.5k insertions

- **API/state:** 25 new Python modules under a top-level `app/`, including its own database engine, SQL models, order/driver/route endpoints, Redis state manager, and consumers.
- **UI/toolchain:** React/TanStack Control Tower dashboard, generated UI components, 9.4k-line npm lockfile, and frontend build/test configuration.
- **Integration:** no Render service/build wiring was added for the React app.

### PR #13 — 18 files, about 44.9k insertions

- **Routing experiment:** 17 files under `services/routing_worker/optimization_project/`, including a 43,740-line Amazon delivery CSV, database access, OSRM matrix calls, a handwritten 2-opt solver, and route persistence.
- **Unified app:** one `services/app.py` edit removes `/login/css` and `/register/css` mounts. Those directories are absent in the current `develop` tree, so keeping the removals avoids static-mount startup failures.

## Findings that must be resolved before accepting the PRs

1. **PR #11 migration order is contradictory for a fresh database.** `2026_11_18_01_driver_payments_earnings.sql` creates the new `driver_earnings` table and enum types. The next migration, `2026_11_19_01_driver_earnings_legacy_archive.sql`, expects to rename a legacy table named `driver_earnings`, then creates the same types and tables. In the checked-in order, it raises on the new table shape or duplicates types. The inspected DB already has the intended new and legacy tables and nullable processed-event columns, but has no migration ledger; do not replay these historical scripts against it. Repair the source migration sequence for fresh installs while preserving the live legacy rows.
2. **PR #11 expands Postgres idempotency beyond the repository invariant.** Its Routing Worker writes `processed_events` for location events, scans, POD, and route-start events as well as delivery outcomes. The provided repository guardrail limits this consumer to terminal outcomes and says location pings must not be deduplicated in Postgres. Preserve the permitted event behavior while restoring that boundary.
3. **PR #11 adds a hard-coded earnings/pricing system.** Base pay, distance bonus, and weight bonus rules are new business policy and exceed the documented first-phase scope. Keep only if the product owner explicitly wants that scope; otherwise remove the earnings tables, APIs, UI, and worker hooks as a coherent slice.
4. **PR #11 changes Docker files despite the repository guardrail.** It edits `docker-compose.yml` and service Dockerfiles, and adds `services/minio/Dockerfile`. Docker files are explicitly out of the active Render workflow and must not change unless requested.
5. **PR #11 adds unapproved Driver Gateway subpackages.** New `driver_api/` and `routes/` directories conflict with the prescribed Gateway layout (`auth/`, `ingestion/`, `storage/` only); keep the functions within the allowed boundaries.
6. **PR #11 can lose a committed route publication.** If VROOM assigns other orders but not the triggering order, the worker commits the routes and leaves the trigger in the pending list. If publishing `route_stream` fails, a retry excludes those now-assigned orders and only reloads a prior route when the trigger itself has a route. Add a durable publish/replay path for every committed route before relying on this consumer.
7. **PR #11 loses driver event time.** `delivery_attempts.occurred_at` and `route_stops.arrived_at` use worker `now` instead of the event timestamp. This collapses offline replay chronology into processing time; agree on event-time semantics and preserve both event and processing times if needed.
8. **PR #12 violates the Control Tower data boundary.** Its new top-level `app/` opens Postgres connections and directly reads/writes orders, routes, and drivers. Control Tower must not access Postgres. The module also duplicates the existing `services/control_tower` package, has no auth dependency on its dashboard/data APIs, hard-codes the UI API base to `127.0.0.1:8000`, and has no deployment/build wiring, so its UI is not connected to a deployable service as submitted.
9. **PR #13 introduces a second routing engine and direct DB writer.** `two_opt.py` hand-writes vehicle routing; the project requires OSRM/VROOM configuration. The experiment omits VROOM’s capacity/time-window constraints, selects a hard-coded test driver, reads only `pending` orders, and writes through a separate synchronous `pg8000` connection. It also changes order statuses without appending `order_events`. `road_distance.py` performs a public OSRM request at import time. Do not merge this implementation into Routing Worker as-is.

## Conflict and merge plan

- PR #11 applies cleanly to `origin/develop` and is the best first functional slice after its event-scope and migration issues are repaired.
- PR #12 targets `feat/core-api`; that branch is already in the `origin/develop` ancestry. Its submitted backend should be ported into the existing service boundaries (or dropped), then the React UI can be wired to the approved APIs and deployment.
- PR #13 is non-mergeable against `develop`. Its only overlapping application path is `services/app.py`; the CSS-mount removals are also present in PR #11 and are correct for the current tree. After resolving that shared hunk, the remaining optimizer still needs replacement with the existing VROOM path or removal from this PR.
- **Recommended order after repair:** #11 → #12 → #13. #11 establishes driver/event contracts, #12 can consume those contracts after its boundary rewrite, and #13 is last because it is currently conflicting and duplicates the routing engine.
- Preserve one reviewable merge at a time. Do not apply migrations to a database as part of branch integration.
