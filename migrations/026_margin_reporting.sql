BEGIN;

ALTER TABLE public.sales ADD COLUMN IF NOT EXISTS codi_provenance text
    CHECK (codi_provenance IS NULL OR (codi_provenance IN ('demo','commercial') AND payment_method='pey'));

CREATE TABLE IF NOT EXISTS public.product_cost_history (
    tenant_id uuid NOT NULL,
    product_id uuid NOT NULL,
    stock_revision bigint NOT NULL,
    effective_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    stock_milli integer NOT NULL,
    unit text NOT NULL,
    tracked boolean NOT NULL,
    unit_cost_cents numeric(32,12) CHECK (unit_cost_cents >= 0),
    receipt_id uuid,
    accepted_milli integer,
    receipt_unit_cost_cents integer,
    PRIMARY KEY (tenant_id,product_id,stock_revision),
    FOREIGN KEY (tenant_id,product_id) REFERENCES public.products(tenant_id,id),
    FOREIGN KEY (tenant_id,receipt_id) REFERENCES public.receipts(tenant_id,id),
    CHECK ((receipt_id IS NULL AND accepted_milli IS NULL AND receipt_unit_cost_cents IS NULL)
           OR (receipt_id IS NOT NULL AND accepted_milli IS NOT NULL AND accepted_milli > 0)),
    CHECK (receipt_unit_cost_cents >= 0),
    CHECK (unit_cost_cents IS NULL OR (stock_milli > 0 AND tracked))
);
CREATE INDEX IF NOT EXISTS product_cost_history_time
    ON public.product_cost_history (tenant_id,product_id,effective_at DESC,stock_revision DESC);
CREATE UNIQUE INDEX IF NOT EXISTS product_cost_history_receipt
    ON public.product_cost_history (tenant_id,receipt_id,product_id) WHERE receipt_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS sales_margin_period
    ON public.sales (tenant_id,(coalesce(paid_at,occurred_at,created_at)),id)
    WHERE status IN ('paid_cash','paid_pey');

CREATE TABLE IF NOT EXISTS public.sale_item_costs (
    tenant_id uuid NOT NULL,
    sale_item_id uuid NOT NULL,
    product_id uuid NOT NULL,
    basis_revision bigint,
    status text NOT NULL CHECK (status IN ('known','unknown','conflict')),
    reason text NOT NULL,
    unit_cost_cents numeric(32,12),
    line_cost_cents bigint,
    PRIMARY KEY (tenant_id,sale_item_id),
    FOREIGN KEY (tenant_id,sale_item_id) REFERENCES public.sale_items(tenant_id,id),
    FOREIGN KEY (tenant_id,product_id) REFERENCES public.products(tenant_id,id),
    FOREIGN KEY (tenant_id,product_id,basis_revision)
        REFERENCES public.product_cost_history(tenant_id,product_id,stock_revision),
    CHECK ((status='known' AND basis_revision IS NOT NULL AND unit_cost_cents IS NOT NULL
            AND line_cost_cents IS NOT NULL AND unit_cost_cents>=0 AND line_cost_cents>=0)
           OR (status<>'known' AND unit_cost_cents IS NULL AND line_cost_cents IS NULL))
);

CREATE TABLE IF NOT EXISTS public.margin_pilot_grants (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id),
    starts_on date NOT NULL,
    ends_on date NOT NULL,
    approved_by text NOT NULL CHECK (btrim(approved_by)<>''),
    approved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id,starts_on,ends_on),
    CHECK (ends_on>=starts_on)
);

DO $$
DECLARE name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['product_cost_history','sale_item_costs','margin_pilot_grants'] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY',name);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY',name);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON public.%I',name);
        EXECUTE format($policy$CREATE POLICY tenant_isolation ON public.%I
            USING (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)
            WITH CHECK (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)$policy$,name);
        EXECUTE format('REVOKE ALL ON public.%I FROM PUBLIC, abarpay_app',name);
    END LOOP;
END $$;
GRANT SELECT, INSERT ON public.product_cost_history, public.sale_item_costs TO abarpay_app;
GRANT SELECT ON public.margin_pilot_grants TO abarpay_app;

CREATE OR REPLACE FUNCTION public.record_product_cost_revision()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    tracked_stock boolean := NEW.kind='producto' AND NOT NEW.unlimited_stock;
    receipt_key uuid := nullif(current_setting('app.cost_receipt_id',true),'')::uuid;
    accepted integer;
    price integer;
    basis numeric(32,12);
BEGIN
    IF TG_OP='UPDATE' THEN
        IF NEW.stock_revision=OLD.stock_revision THEN RETURN NEW; END IF;
        IF receipt_key IS NOT NULL AND NEW.stock_milli>OLD.stock_milli THEN
            SELECT rl.qty_milli-rl.damaged_milli,pol.unit_cost_cents INTO accepted,price
            FROM public.receipts r
            JOIN public.receipt_lines rl ON (rl.tenant_id,rl.receipt_id)=(r.tenant_id,r.id)
            JOIN public.purchase_order_lines pol ON
                (pol.tenant_id,pol.order_id,pol.product_id)=(r.tenant_id,r.purchase_order_id,rl.product_id)
            WHERE r.tenant_id=NEW.tenant_id AND r.id=receipt_key AND r.status='awaiting_approval'
              AND rl.product_id=NEW.id AND pol.unit=NEW.unit
              AND rl.qty_milli-rl.damaged_milli=NEW.stock_milli::bigint-OLD.stock_milli;
        END IF;
        IF tracked_stock AND OLD.kind='producto' AND NOT OLD.unlimited_stock AND OLD.unit=NEW.unit
           AND NEW.stock_milli>0 THEN
            SELECT h.unit_cost_cents INTO basis FROM public.product_cost_history h
            WHERE h.tenant_id=OLD.tenant_id AND h.product_id=OLD.id AND h.stock_revision=OLD.stock_revision;

            IF NEW.stock_milli>OLD.stock_milli THEN
                basis := CASE WHEN price IS NULL THEN NULL
                              WHEN OLD.stock_milli<=0 THEN price
                              ELSE (OLD.stock_milli*basis + accepted::numeric*price)/NEW.stock_milli END;
            END IF;
        END IF;
    END IF;

    INSERT INTO public.product_cost_history
        (tenant_id,product_id,stock_revision,stock_milli,unit,tracked,unit_cost_cents,
         receipt_id,accepted_milli,receipt_unit_cost_cents)
    VALUES (NEW.tenant_id,NEW.id,NEW.stock_revision,NEW.stock_milli,NEW.unit,tracked_stock,basis,
            CASE WHEN accepted IS NOT NULL THEN receipt_key END,accepted,price);
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION public.record_product_cost_revision() FROM PUBLIC;
DROP TRIGGER IF EXISTS record_product_cost_revision ON public.products;
CREATE TRIGGER record_product_cost_revision AFTER INSERT OR UPDATE ON public.products
    FOR EACH ROW EXECUTE FUNCTION public.record_product_cost_revision();

COMMIT;
