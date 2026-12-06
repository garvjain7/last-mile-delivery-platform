-- Existing drivers stay unassigned until an administrator maps each driver to a warehouse.
-- Routing excludes drivers whose home_warehouse_id is NULL.
ALTER TABLE drivers
    ADD COLUMN home_warehouse_id uuid REFERENCES warehouses(id) ON DELETE RESTRICT;

CREATE INDEX idx_drivers_home_warehouse
    ON drivers (home_warehouse_id);
