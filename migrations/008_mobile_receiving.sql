BEGIN;

ALTER TABLE purchase_orders ADD COLUMN IF NOT EXISTS created_by uuid;
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS created_by uuid;
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS approved_by uuid;
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS shipment_ref text;
ALTER TABLE receipts ADD COLUMN IF NOT EXISTS excess_reason text;

CREATE UNIQUE INDEX IF NOT EXISTS receipt_unique_shipment
    ON receipts (tenant_id, lower(shipment_ref)) WHERE shipment_ref IS NOT NULL;

CREATE TABLE IF NOT EXISTS purchase_order_lines (
    tenant_id uuid NOT NULL,
    order_id uuid NOT NULL,
    product_id uuid NOT NULL,
    qty_milli integer NOT NULL CHECK (qty_milli > 0),
    unit_cost_cents integer CHECK (unit_cost_cents >= 0),
    unit text NOT NULL,
    PRIMARY KEY (tenant_id, order_id, product_id),
    FOREIGN KEY (tenant_id, order_id) REFERENCES purchase_orders (tenant_id, id),
    FOREIGN KEY (tenant_id, product_id) REFERENCES products (tenant_id, id)
);
CREATE TABLE IF NOT EXISTS receipt_lines (
    tenant_id uuid NOT NULL,
    receipt_id uuid NOT NULL,
    product_id uuid NOT NULL,
    qty_milli integer NOT NULL CHECK (qty_milli > 0),
    PRIMARY KEY (tenant_id, receipt_id, product_id),
    FOREIGN KEY (tenant_id, receipt_id) REFERENCES receipts (tenant_id, id),
    FOREIGN KEY (tenant_id, product_id) REFERENCES products (tenant_id, id)
);

ALTER TABLE purchase_order_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE purchase_order_lines FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS purchase_order_lines_tenant_isolation ON purchase_order_lines;
CREATE POLICY purchase_order_lines_tenant_isolation ON purchase_order_lines
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
ALTER TABLE receipt_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE receipt_lines FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS receipt_lines_tenant_isolation ON receipt_lines;
CREATE POLICY receipt_lines_tenant_isolation ON receipt_lines
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);

REVOKE UPDATE, DELETE ON purchase_order_lines, receipt_lines FROM abarpay_app;
GRANT SELECT, INSERT ON purchase_order_lines, receipt_lines TO abarpay_app;
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS receipt_id uuid;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'inventory_movement_receipt_fk'
                   AND conrelid = 'inventory_movements'::regclass) THEN
        ALTER TABLE inventory_movements ADD CONSTRAINT inventory_movement_receipt_fk
            FOREIGN KEY (tenant_id, receipt_id) REFERENCES receipts (tenant_id, id);
    END IF;
END;
$$;
COMMIT;
