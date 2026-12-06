-- Merchant portal ownership, order rejection context, and in-app notifications.
-- Existing merchant memberships represent the first owner provisioned by admin.
CREATE TYPE merchant_member_role AS ENUM ('owner', 'member');
ALTER TABLE merchant_members
    ADD COLUMN member_role merchant_member_role NOT NULL DEFAULT 'member';
UPDATE merchant_members SET member_role = 'owner';
CREATE UNIQUE INDEX uq_merchant_members_user ON merchant_members (user_id);

CREATE TYPE order_reason AS ENUM (
    'out_of_stock', 'invalid_customer_details', 'unable_to_fulfil', 'customer_requested', 'other'
);
ALTER TABLE order_events
    ADD COLUMN reason_code order_reason,
    ADD COLUMN note text,
    ADD COLUMN metadata jsonb,
    ADD CONSTRAINT chk_reason_other_has_note
        CHECK (reason_code IS DISTINCT FROM 'other' OR note IS NOT NULL);

CREATE TYPE notification_type AS ENUM (
    'order_placed', 'order_received', 'order_delivered', 'order_attempt_failed', 'order_returned'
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
CREATE INDEX idx_notifications_user_created
    ON notifications (user_id, created_at DESC, id DESC);
CREATE INDEX idx_notifications_user_unread
    ON notifications (user_id) WHERE read_at IS NULL;
CREATE INDEX idx_orders_merchant_status ON orders (merchant_id, status);
CREATE INDEX idx_orders_merchant_placed ON orders (merchant_id, created_at) WHERE status = 'placed';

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
