BEGIN;

CREATE TABLE IF NOT EXISTS public.purchase_suppliers (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id),
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120),
    contact text CHECK (length(contact) <= 160),
    active boolean NOT NULL DEFAULT true,
    PRIMARY KEY (tenant_id, id)
);
CREATE UNIQUE INDEX IF NOT EXISTS purchase_supplier_name
    ON public.purchase_suppliers (tenant_id, lower(name));

ALTER TABLE public.purchase_orders ADD COLUMN IF NOT EXISTS supplier_id uuid;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.purchase_orders'::regclass
                   AND conname='purchase_order_supplier') THEN
        ALTER TABLE public.purchase_orders ADD CONSTRAINT purchase_order_supplier
            FOREIGN KEY (tenant_id, supplier_id) REFERENCES public.purchase_suppliers (tenant_id, id);
    END IF;
END
$$;

CREATE UNIQUE INDEX IF NOT EXISTS purchase_receipt_order_key
    ON public.receipts (tenant_id, purchase_order_id, id);

CREATE TABLE IF NOT EXISTS public.purchase_invoices (
    tenant_id uuid NOT NULL,
    order_id uuid NOT NULL,
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    supplier_key text NOT NULL,
    reference text NOT NULL CHECK (length(btrim(reference)) BETWEEN 1 AND 120),
    invoice_date date NOT NULL,
    subtotal_cents bigint NOT NULL CHECK (subtotal_cents >= 0),
    recorded_by uuid NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, order_id, id),
    FOREIGN KEY (tenant_id, order_id) REFERENCES public.purchase_orders (tenant_id, id),
    FOREIGN KEY (tenant_id, recorded_by) REFERENCES public.memberships (tenant_id, user_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS purchase_invoice_supplier_reference
    ON public.purchase_invoices (tenant_id, supplier_key, lower(reference));

CREATE TABLE IF NOT EXISTS public.purchase_invoice_receipts (
    tenant_id uuid NOT NULL,
    order_id uuid NOT NULL,
    invoice_id uuid NOT NULL,
    receipt_id uuid NOT NULL,
    PRIMARY KEY (tenant_id, receipt_id),
    FOREIGN KEY (tenant_id, order_id, invoice_id) REFERENCES public.purchase_invoices (tenant_id, order_id, id),
    FOREIGN KEY (tenant_id, order_id, receipt_id) REFERENCES public.receipts (tenant_id, purchase_order_id, id)
);
CREATE INDEX IF NOT EXISTS purchase_invoice_receipt_lookup
    ON public.purchase_invoice_receipts (tenant_id, order_id, invoice_id);

CREATE TABLE IF NOT EXISTS public.purchase_invoice_lines (
    tenant_id uuid NOT NULL,
    order_id uuid NOT NULL,
    invoice_id uuid NOT NULL,
    product_id uuid NOT NULL,
    qty_milli bigint NOT NULL CHECK (qty_milli > 0),
    unit_cost_cents integer NOT NULL CHECK (unit_cost_cents >= 0),
    PRIMARY KEY (tenant_id, order_id, invoice_id, product_id),
    FOREIGN KEY (tenant_id, order_id, invoice_id) REFERENCES public.purchase_invoices (tenant_id, order_id, id),
    FOREIGN KEY (tenant_id, order_id, product_id) REFERENCES public.purchase_order_lines (tenant_id, order_id, product_id)
);

DO $$
DECLARE tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['purchase_suppliers', 'purchase_invoices', 'purchase_invoice_receipts',
                              'purchase_invoice_lines']
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', tbl);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON public.%I', tbl);
        EXECUTE format('CREATE POLICY tenant_isolation ON public.%I
            USING (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid)
            WITH CHECK (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid)', tbl);
        EXECUTE format('REVOKE UPDATE, DELETE ON public.%I FROM abarpay_app', tbl);
        EXECUTE format('GRANT SELECT, INSERT ON public.%I TO abarpay_app', tbl);
    END LOOP;
END
$$;
GRANT UPDATE (name, contact, active) ON public.purchase_suppliers TO abarpay_app;
COMMIT;
