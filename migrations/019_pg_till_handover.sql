BEGIN;
ALTER TABLE public.till_shifts
    ALTER COLUMN expected_cents TYPE bigint,
    ALTER COLUMN variance_cents TYPE bigint,
    ADD COLUMN IF NOT EXISTS delivered_at timestamptz,
    ADD COLUMN IF NOT EXISTS delivered_by uuid,
    ADD COLUMN IF NOT EXISTS reviewed_at timestamptz,
    ADD COLUMN IF NOT EXISTS reviewed_by uuid,
    ADD COLUMN IF NOT EXISTS review_reason text;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='till_delivered_by_membership'
                   AND conrelid='public.till_shifts'::regclass) THEN
        ALTER TABLE public.till_shifts ADD CONSTRAINT till_delivered_by_membership
            FOREIGN KEY (tenant_id, delivered_by) REFERENCES public.memberships (tenant_id, user_id);
        ALTER TABLE public.till_shifts ADD CONSTRAINT till_reviewed_by_membership
            FOREIGN KEY (tenant_id, reviewed_by) REFERENCES public.memberships (tenant_id, user_id);
    END IF;
END
$$;
CREATE UNIQUE INDEX IF NOT EXISTS till_one_in_progress
    ON public.till_shifts (tenant_id, store_id) WHERE status IN ('open', 'counted');
CREATE INDEX IF NOT EXISTS till_shift_timeline
    ON public.till_shifts (tenant_id, store_id, opened_at DESC);

CREATE TABLE IF NOT EXISTS public.till_movements (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    shift_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('in', 'out', 'sale')),
    tender text NOT NULL CHECK (tender IN ('cash', 'transfer', 'other')),
    amount_cents integer NOT NULL CHECK (amount_cents >= 0),
    sale_id uuid,
    reason text,
    occurred_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    after_count boolean NOT NULL DEFAULT false,
    FOREIGN KEY (tenant_id, shift_id) REFERENCES public.till_shifts (tenant_id, id),
    FOREIGN KEY (tenant_id, actor_id) REFERENCES public.memberships (tenant_id, user_id),
    FOREIGN KEY (tenant_id, sale_id) REFERENCES public.sales (tenant_id, id),
    UNIQUE (tenant_id, sale_id),
    CHECK ((kind = 'sale' AND sale_id IS NOT NULL AND tender = 'cash') OR
           (kind IN ('in','out') AND sale_id IS NULL AND amount_cents > 0 AND reason IS NOT NULL AND NOT after_count))
);
CREATE INDEX IF NOT EXISTS till_movement_order
    ON public.till_movements (tenant_id, shift_id, after_count, recorded_at, id);

CREATE TABLE IF NOT EXISTS public.till_intents (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id),
    key uuid NOT NULL,
    fingerprint text NOT NULL,
    outcome jsonb NOT NULL,
    PRIMARY KEY (tenant_id, key)
);

ALTER TABLE public.till_movements ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.till_movements FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS till_movements_tenant_isolation ON public.till_movements;
CREATE POLICY till_movements_tenant_isolation ON public.till_movements
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
ALTER TABLE public.till_intents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.till_intents FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS till_intents_tenant_isolation ON public.till_intents;
CREATE POLICY till_intents_tenant_isolation ON public.till_intents
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT ON public.till_movements, public.till_intents TO abarpay_app;

-- A counted snapshot stays frozen through delivery, review and late imports.
CREATE OR REPLACE FUNCTION public.preserve_till_count()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF OLD.closed_at IS NOT NULL AND
       ROW(OLD.opened_at,OLD.opened_by,OLD.opening_float_cents,OLD.closed_at,OLD.closed_by,
           OLD.expected_cents,OLD.counted_cents,OLD.variance_cents) IS DISTINCT FROM
       ROW(NEW.opened_at,NEW.opened_by,NEW.opening_float_cents,NEW.closed_at,NEW.closed_by,
           NEW.expected_cents,NEW.counted_cents,NEW.variance_cents) THEN
        RAISE EXCEPTION 'A recorded drawer count is immutable';
    END IF;
    RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS preserve_till_count ON public.till_shifts;
CREATE TRIGGER preserve_till_count BEFORE UPDATE ON public.till_shifts
    FOR EACH ROW EXECUTE FUNCTION public.preserve_till_count();

CREATE OR REPLACE FUNCTION public.lock_till_actor(p_tenant uuid, p_user uuid, p_owner boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF p_tenant IS DISTINCT FROM NULLIF(current_setting('app.tenant_id', true), '')::uuid
       OR p_user IS DISTINCT FROM NULLIF(current_setting('app.user_id', true), '')::uuid THEN
        RETURN false;
    END IF;
    PERFORM 1 FROM public.tenants WHERE id=p_tenant AND status='active' FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM 1 FROM public.memberships
    WHERE tenant_id=p_tenant AND user_id=p_user AND active
      AND (role='owner' OR (NOT p_owner AND role='employee' AND can_sell)) FOR SHARE;
    RETURN FOUND;
END
$$;
REVOKE ALL ON FUNCTION public.lock_till_actor(uuid, uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lock_till_actor(uuid, uuid, boolean) TO abarpay_app;

-- Capture a sale in its original shift. The cash sale, inventory and drawer
-- movement commit together. Only a cash sale can change the drawer ledger.
CREATE OR REPLACE FUNCTION public.attach_till_sale()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    shift record;
    happened timestamptz := coalesce(NEW.occurred_at, NEW.paid_at, NEW.created_at);
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('till:' || NEW.tenant_id::text, 0));
    SELECT id, closed_at INTO shift FROM public.till_shifts
    WHERE tenant_id=NEW.tenant_id AND store_id=NEW.store_id
      AND opened_at<=happened AND (closed_at IS NULL OR happened<closed_at)
    ORDER BY opened_at DESC, id DESC LIMIT 1;
    IF FOUND THEN
        INSERT INTO public.till_movements
            (tenant_id,shift_id,actor_id,kind,tender,amount_cents,sale_id,occurred_at,after_count)
        VALUES (NEW.tenant_id,shift.id,NEW.employee_id,'sale','cash',NEW.charged_cents,NEW.id,
                happened,shift.closed_at IS NOT NULL);
    END IF;
    RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS attach_till_sale ON public.sales;
CREATE TRIGGER attach_till_sale AFTER INSERT ON public.sales FOR EACH ROW
    WHEN (NEW.payment_method='cash' AND NEW.status='paid_cash') EXECUTE FUNCTION public.attach_till_sale();
COMMIT;
