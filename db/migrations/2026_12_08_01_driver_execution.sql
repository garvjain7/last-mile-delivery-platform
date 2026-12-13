-- Driver execution contract. The integration database already has these
-- tables; this idempotent migration covers environments that were created
-- from the older checked-in schema.
BEGIN;

DO $$
BEGIN
    CREATE TYPE attempt_outcome AS ENUM ('delivered', 'failed');
EXCEPTION WHEN duplicate_object THEN
    NULL;
END;
$$;

ALTER TABLE route_stops
    ADD COLUMN IF NOT EXISTS planned_distance_m integer CHECK (planned_distance_m >= 0),
    ADD COLUMN IF NOT EXISTS failure_notes text;

CREATE TABLE IF NOT EXISTS delivery_attempts (
    id              uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    order_id        uuid NOT NULL REFERENCES orders(id),
    route_stop_id   uuid NOT NULL REFERENCES route_stops(id),
    driver_id       uuid NOT NULL REFERENCES drivers(user_id),
    outcome         attempt_outcome NOT NULL,
    failure_reason  failure_reason,
    pod_photo_url   text,
    client_event_id uuid NOT NULL UNIQUE,
    occurred_at     timestamptz NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CHECK ((outcome = 'failed') = (failure_reason IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS delivery_proof (
    id            uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    route_id      uuid NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    order_id      uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    driver_id     uuid NOT NULL REFERENCES drivers(user_id) ON DELETE CASCADE,
    proof_type    text NOT NULL CHECK (proof_type IN ('photo', 'signature', 'recipient_name')),
    proof_url     text,
    notes         text,
    captured_at   timestamptz NOT NULL DEFAULT now(),
    route_stop_id uuid REFERENCES route_stops(id) ON DELETE CASCADE,
    object_key    text
);

CREATE TABLE IF NOT EXISTS package_scans (
    id             uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    route_id       uuid NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    order_id       uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    driver_id      uuid NOT NULL REFERENCES drivers(user_id) ON DELETE CASCADE,
    stage          text NOT NULL CHECK (stage IN ('pickup', 'stop')),
    tracking_token text NOT NULL,
    is_valid       boolean NOT NULL DEFAULT true,
    scanned_at     timestamptz NOT NULL DEFAULT now(),
    route_stop_id  uuid REFERENCES route_stops(id) ON DELETE CASCADE,
    event_type     text NOT NULL DEFAULT 'package.scanned'
                   CHECK (event_type IN ('package.scanned', 'pickup.confirmed'))
);

CREATE TABLE IF NOT EXISTS processed_events (
    event_id      uuid PRIMARY KEY,
    event_type    text NOT NULL,
    processed_at  timestamptz NOT NULL DEFAULT now(),
    driver_id     uuid REFERENCES drivers(user_id),
    route_id      uuid REFERENCES routes(id),
    route_stop_id uuid REFERENCES route_stops(id),
    status        text CHECK (status IN ('committed', 'rejected')),
    reject_reason text
);

CREATE TABLE IF NOT EXISTS delivery_exceptions (
    id             uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    route_id       uuid NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    order_id       uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    driver_id      uuid NOT NULL REFERENCES drivers(user_id) ON DELETE CASCADE,
    failure_reason failure_reason,
    notes          text,
    return_to_hub  boolean NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_delivery_proof_order_captured
    ON delivery_proof (order_id, captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_package_scans_route_stop_scanned
    ON package_scans (route_stop_id, scanned_at DESC);

COMMIT;
