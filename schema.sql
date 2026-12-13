-- =====================================================================
-- 1. EXTENSIONS
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS postgis;

-- =====================================================================
-- 2. ENUMS
-- =====================================================================
CREATE TYPE user_role AS ENUM (
    'customer', 'merchant', 'dispatcher', 'driver', 'fleet_manager', 'admin'
);

CREATE TYPE order_status AS ENUM (
    'placed', 'sent', 'pending', 'assigned', 'out_for_delivery', 'delivered', 'attempt_failed', 'returned', 'cancelled'
);

CREATE TYPE merchant_member_role AS ENUM ('owner', 'member');

CREATE TYPE order_reason AS ENUM (
    'out_of_stock', 'invalid_customer_details', 'unable_to_fulfil', 'customer_requested', 'other'
);

CREATE TYPE notification_type AS ENUM (
    'order_placed', 'order_received', 'order_delivered', 'order_attempt_failed', 'order_returned'
);

CREATE TYPE vehicle_type AS ENUM (
    'two_wheeler', 'three_wheeler', 'van', 'light_truck'
);

CREATE TYPE driver_status AS ENUM (
    'pending', 'offline', 'available', 'on_route', 'rejected'
);

CREATE TYPE route_status AS ENUM (
    'planned', 'in_progress', 'completed', 'cancelled'
);

CREATE TYPE stop_status AS ENUM (
    'pending', 'delivered', 'failed', 'skipped'
);

CREATE TYPE failure_reason AS ENUM (
    'recipient_unavailable', 'wrong_address', 'refused', 'other'
);

CREATE TYPE attempt_outcome AS ENUM ('delivered', 'failed');

-- =====================================================================
-- 3. TABLES
-- =====================================================================

-- Auth
CREATE TABLE users (
    id                  uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    email               citext      UNIQUE,
    phone               text        UNIQUE CHECK (phone ~ '^\+[1-9][0-9]{7,14}$'),
    password_hash       text        NOT NULL,
    full_name           text        NOT NULL,
    is_active           boolean     NOT NULL DEFAULT true,
    failed_login_count  integer     NOT NULL DEFAULT 0,
    locked_until        timestamptz,
    last_login_at       timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT users_has_identifier CHECK (email IS NOT NULL OR phone IS NOT NULL)
);

CREATE TABLE user_roles (
    user_id     uuid        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role        user_role   NOT NULL,
    granted_at  timestamptz NOT NULL DEFAULT now(),
    granted_by  uuid        REFERENCES users(id) ON DELETE SET NULL,
    PRIMARY KEY (user_id, role)
);

CREATE TABLE refresh_tokens (
    id          uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id     uuid        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  text        NOT NULL UNIQUE,
    expires_at  timestamptz NOT NULL,
    revoked_at  timestamptz,
    rotated_at  timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE password_reset_tokens (
    id          uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id     uuid        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  text        NOT NULL UNIQUE,
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Domain
CREATE TABLE merchants (
    id             uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    name           text        NOT NULL,
    contact_email  citext,
    contact_phone  text        CHECK (contact_phone ~ '^\+[1-9][0-9]{7,14}$'),
    is_active      boolean     NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE warehouses (
    id          uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    code        text        NOT NULL UNIQUE,
    name        text        NOT NULL,
    address     text        NOT NULL,
    location    geography(Point, 4326) NOT NULL,   -- (lon, lat)
    is_active   boolean     NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Scoping: which merchant(s) / warehouse(s) a user belongs to.
CREATE TABLE merchant_members (
    user_id      uuid        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    merchant_id  uuid        NOT NULL REFERENCES merchants(id) ON DELETE CASCADE,
    member_role  merchant_member_role NOT NULL DEFAULT 'member',
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, merchant_id)
);

CREATE UNIQUE INDEX uq_merchant_members_user ON merchant_members (user_id);

CREATE TABLE warehouse_staff (
    user_id       uuid        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    warehouse_id  uuid        NOT NULL REFERENCES warehouses(id) ON DELETE CASCADE,
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, warehouse_id)
);

CREATE TABLE vehicles (
    id                   uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    type                 vehicle_type  NOT NULL,
    registration_number  text          NOT NULL UNIQUE,
    max_weight_kg        numeric(10,3) NOT NULL CHECK (max_weight_kg > 0),
    max_volume_m3        numeric(10,4) NOT NULL CHECK (max_volume_m3 > 0),
    is_active            boolean       NOT NULL DEFAULT true,
    created_at           timestamptz   NOT NULL DEFAULT now(),
    updated_at           timestamptz   NOT NULL DEFAULT now()
);

CREATE TABLE drivers (
    user_id            uuid PRIMARY KEY REFERENCES users(id) ON DELETE RESTRICT,
    vehicle_id         uuid          UNIQUE REFERENCES vehicles(id),
    home_warehouse_id  uuid          REFERENCES warehouses(id) ON DELETE RESTRICT,
    status             driver_status NOT NULL DEFAULT 'pending',
    created_at         timestamptz   NOT NULL DEFAULT now(),
    updated_at         timestamptz   NOT NULL DEFAULT now()
);
CREATE INDEX idx_drivers_home_warehouse ON drivers (home_warehouse_id);

CREATE TABLE orders (
    id                  uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    merchant_id         uuid          NOT NULL REFERENCES merchants(id),
    merchant_order_ref  text          NOT NULL,
    warehouse_id        uuid          REFERENCES warehouses(id),
    customer_id         uuid          REFERENCES users(id),   -- NULL = link-only (guest) order
    idempotency_key     text,
    status              order_status  NOT NULL DEFAULT 'placed',
    recipient_name      text          NOT NULL,
    recipient_phone     text          NOT NULL CHECK (recipient_phone ~ '^\+[1-9][0-9]{7,14}$'),
    delivery_address    text          NOT NULL,
    delivery_location   geography(Point, 4326) NOT NULL,   -- (lon, lat)
    window_earliest     timestamptz,
    window_latest       timestamptz,
    weight_kg           numeric(10,3) NOT NULL CHECK (weight_kg > 0),
    volume_m3           numeric(10,4) NOT NULL CHECK (volume_m3 > 0),
    tracking_token      text          NOT NULL UNIQUE,
    created_at          timestamptz   NOT NULL DEFAULT now(),
    updated_at          timestamptz   NOT NULL DEFAULT now(),
    UNIQUE (merchant_id, merchant_order_ref),
    CHECK ((window_earliest IS NULL) = (window_latest IS NULL)),
    CHECK (window_latest > window_earliest)
);

CREATE TABLE routes (
    id                  uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    warehouse_id        uuid NOT NULL REFERENCES warehouses(id),
    driver_id           uuid NOT NULL REFERENCES drivers(user_id),
    vehicle_id          uuid NOT NULL REFERENCES vehicles(id),
    status              route_status NOT NULL DEFAULT 'planned',

    -- Optimistic concurrency control.
    -- Increment whenever the route plan is changed.
    version             integer NOT NULL DEFAULT 1 CHECK (version > 0),
    total_distance_m    integer CHECK (total_distance_m >= 0),
    total_duration_s    integer CHECK (total_duration_s >= 0),
    started_at          timestamptz,
    completed_at        timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE route_stops (
    id                  uuid PRIMARY KEY DEFAULT uuid_generate_v4(),

    route_id            uuid NOT NULL
                        REFERENCES routes(id)
                        ON DELETE CASCADE,

    order_id            uuid NOT NULL
                        REFERENCES orders(id),

    -- Position in the planned delivery sequence.
    sequence            integer NOT NULL
                        CHECK (sequence > 0),

    status              stop_status NOT NULL DEFAULT 'pending',

    failure_reason      failure_reason,

    -- Snapshot of orders.delivery_location at planning time.
    planned_location    geography(Point, 4326) NOT NULL,   -- (lon, lat)

    planned_arrival_at  timestamptz NOT NULL,

    arrived_at          timestamptz,
    completed_at        timestamptz,
    planned_distance_m  integer CHECK (planned_distance_m >= 0),
    failure_notes       text,

    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),

    -- An order appears at most once in a particular route.
    UNIQUE (route_id, order_id),

    -- No two stops can occupy the same position.
    UNIQUE (route_id, sequence) DEFERRABLE INITIALLY DEFERRED,

    CHECK ((status = 'failed') = (failure_reason IS NOT NULL)),
    CHECK ((status IN ('delivered', 'failed')) = (completed_at IS NOT NULL))
);

-- Append-only history of orders.status changes (never updated or deleted).
CREATE TABLE order_events (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id       uuid         NOT NULL REFERENCES orders(id),
    from_status    order_status,                          -- NULL on creation
    to_status      order_status NOT NULL,
    route_stop_id  uuid         REFERENCES route_stops(id),
    actor_user_id  uuid         REFERENCES users(id),     -- NULL = system
    reason_code    order_reason,
    note           text,
    metadata       jsonb,
    occurred_at    timestamptz  NOT NULL DEFAULT now(),
    CHECK (from_status IS DISTINCT FROM to_status),
    CHECK (reason_code IS DISTINCT FROM 'other' OR note IS NOT NULL)
);

-- Driver execution records. OTP values deliberately stay in Redis, never here.
CREATE TABLE delivery_attempts (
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

CREATE TABLE delivery_proof (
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

CREATE TABLE package_scans (
    id            uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    route_id      uuid NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    order_id      uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    driver_id     uuid NOT NULL REFERENCES drivers(user_id) ON DELETE CASCADE,
    stage         text NOT NULL CHECK (stage IN ('pickup', 'stop')),
    tracking_token text NOT NULL,
    is_valid      boolean NOT NULL DEFAULT true,
    scanned_at    timestamptz NOT NULL DEFAULT now(),
    route_stop_id uuid REFERENCES route_stops(id) ON DELETE CASCADE,
    event_type    text NOT NULL DEFAULT 'package.scanned'
                  CHECK (event_type IN ('package.scanned', 'pickup.confirmed'))
);

CREATE TABLE processed_events (
    event_id      uuid PRIMARY KEY,
    event_type    text NOT NULL,
    processed_at  timestamptz NOT NULL DEFAULT now(),
    driver_id     uuid REFERENCES drivers(user_id),
    route_id      uuid REFERENCES routes(id),
    route_stop_id uuid REFERENCES route_stops(id),
    status        text CHECK (status IN ('committed', 'rejected')),
    reject_reason text
);

CREATE TABLE delivery_exceptions (
    id             uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    route_id       uuid NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    order_id       uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    driver_id      uuid NOT NULL REFERENCES drivers(user_id) ON DELETE CASCADE,
    failure_reason failure_reason,
    notes          text,
    return_to_hub  boolean NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE notifications (
    id          uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    merchant_id uuid NOT NULL REFERENCES merchants(id),
    order_id    uuid NOT NULL REFERENCES orders(id),
    type        notification_type NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    read_at     timestamptz
);

-- Admin audit log is append-only; the migration also provisions it on existing databases.
CREATE TABLE admin_audit_log (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_user_id  uuid        REFERENCES users(id) ON DELETE SET NULL,
    action         text        NOT NULL,
    target_type    text        NOT NULL CHECK (target_type IN ('user','driver','merchant','warehouse')),
    target_id      uuid        NOT NULL,
    target_label   text        NOT NULL,
    details        jsonb       NOT NULL DEFAULT '{}'::jsonb,
    ip             inet,
    occurred_at    timestamptz NOT NULL DEFAULT now()
);

-- =====================================================================
-- 4. INDEXES
-- (UNIQUE constraints above create their own indexes and stay inline)
-- =====================================================================
CREATE INDEX idx_user_roles_role
    ON user_roles (role);

CREATE UNIQUE INDEX uq_merchants_name_ci
    ON merchants (lower(btrim(name)));

CREATE INDEX idx_refresh_tokens_user_active
    ON refresh_tokens (user_id) WHERE revoked_at IS NULL;

CREATE INDEX idx_password_reset_user_pending
    ON password_reset_tokens (user_id) WHERE used_at IS NULL;

CREATE INDEX idx_warehouses_location
    ON warehouses USING GIST (location);

CREATE INDEX idx_orders_warehouse_active
    ON orders (warehouse_id, status)
    WHERE status IN ('placed', 'sent', 'pending', 'assigned', 'out_for_delivery', 'attempt_failed');

CREATE INDEX idx_orders_delivery_location
    ON orders USING GIST (delivery_location);

CREATE INDEX idx_orders_merchant_created
    ON orders (merchant_id, created_at DESC);

CREATE INDEX idx_orders_customer_created
    ON orders (customer_id, created_at DESC) WHERE customer_id IS NOT NULL;

CREATE INDEX idx_orders_created
    ON orders (created_at DESC, id DESC);

CREATE UNIQUE INDEX uq_orders_customer_idempotency_key
    ON orders (customer_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE UNIQUE INDEX uq_routes_driver_active
    ON routes (driver_id)
    WHERE status IN ('planned', 'in_progress');

CREATE INDEX idx_routes_warehouse_active
    ON routes (warehouse_id, status)
    WHERE status IN ('planned', 'in_progress');

CREATE INDEX idx_routes_driver_created
    ON routes (driver_id, created_at DESC);

CREATE UNIQUE INDEX uq_route_stops_order_pending
    ON route_stops (order_id)
    WHERE status = 'pending';

CREATE INDEX idx_route_stops_order
    ON route_stops (order_id);

CREATE INDEX idx_route_stops_planned_location
    ON route_stops USING GIST (planned_location);

CREATE INDEX idx_delivery_proof_order_captured
    ON delivery_proof (order_id, captured_at DESC);
CREATE INDEX idx_package_scans_route_stop_scanned
    ON package_scans (route_stop_id, scanned_at DESC);

CREATE INDEX idx_order_events_order
    ON order_events (order_id, occurred_at, id);

CREATE INDEX idx_order_events_occurred
    ON order_events (occurred_at, to_status);

CREATE INDEX idx_merchant_members_merchant
    ON merchant_members (merchant_id);

CREATE INDEX idx_orders_merchant_status
    ON orders (merchant_id, status);

CREATE INDEX idx_orders_merchant_placed
    ON orders (merchant_id, created_at)
    WHERE status = 'placed';

CREATE INDEX idx_notifications_user_created
    ON notifications (user_id, created_at DESC, id DESC);

CREATE INDEX idx_notifications_user_unread
    ON notifications (user_id)
    WHERE read_at IS NULL;

CREATE INDEX idx_audit_occurred ON admin_audit_log (occurred_at DESC, id DESC);
CREATE INDEX idx_audit_actor ON admin_audit_log (actor_user_id, occurred_at DESC);
CREATE INDEX idx_audit_target ON admin_audit_log (target_type, target_id);

CREATE INDEX idx_warehouse_staff_warehouse
    ON warehouse_staff (warehouse_id);

CREATE INDEX idx_drivers_status
    ON drivers (status);

CREATE FUNCTION fn_order_event_notify() RETURNS trigger AS $$
DECLARE notification_kind notification_type;
BEGIN
  notification_kind := CASE
    WHEN NEW.to_status = 'placed' AND NEW.from_status IS NULL THEN 'order_placed'::notification_type
    WHEN NEW.to_status = 'pending' AND NEW.from_status = 'sent' THEN 'order_received'::notification_type
    WHEN NEW.to_status = 'delivered' THEN 'order_delivered'::notification_type
    WHEN NEW.to_status = 'attempt_failed' THEN 'order_attempt_failed'::notification_type
    WHEN NEW.to_status = 'returned' THEN 'order_returned'::notification_type
  END;
  IF notification_kind IS NULL THEN RETURN NEW; END IF;
  INSERT INTO notifications (user_id, merchant_id, order_id, type)
  SELECT mm.user_id, o.merchant_id, o.id, notification_kind
  FROM orders o
  JOIN merchant_members mm ON mm.merchant_id = o.merchant_id
  JOIN users u ON u.id = mm.user_id AND u.is_active
  WHERE o.id = NEW.order_id;
  RETURN NEW;
END $$ LANGUAGE plpgsql;

CREATE TRIGGER trg_order_event_notify
AFTER INSERT ON order_events FOR EACH ROW EXECUTE FUNCTION fn_order_event_notify();

CREATE FUNCTION admin_audit_log_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'admin_audit_log is append-only'; END $$;

CREATE TRIGGER trg_admin_audit_log_immutable
BEFORE UPDATE OR DELETE ON admin_audit_log
FOR EACH ROW EXECUTE FUNCTION admin_audit_log_immutable();
