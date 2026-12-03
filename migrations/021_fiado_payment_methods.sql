BEGIN;

ALTER TABLE public.fiado_entries
    ADD COLUMN IF NOT EXISTS payment_method text
        CHECK (payment_method IS NULL OR (kind = 'payment' AND payment_method IN ('cash', 'transfer'))),
    ADD COLUMN IF NOT EXISTS settles_balance boolean NOT NULL DEFAULT false
        CHECK (NOT settles_balance OR (kind = 'payment' AND payment_method IS NOT NULL));

ALTER TABLE public.till_movements
    ADD COLUMN IF NOT EXISTS fiado_entry_id uuid;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'till_fiado_entry'
                   AND conrelid = 'public.till_movements'::regclass) THEN
        ALTER TABLE public.till_movements
            ADD CONSTRAINT till_fiado_entry FOREIGN KEY (tenant_id, fiado_entry_id)
                REFERENCES public.fiado_entries (tenant_id, id),
            ADD CONSTRAINT till_fiado_cash_inflow
                CHECK (fiado_entry_id IS NULL OR (kind = 'in' AND tender = 'cash'));
    END IF;
END
$$;
CREATE UNIQUE INDEX IF NOT EXISTS till_one_movement_per_fiado_entry
    ON public.till_movements (tenant_id, fiado_entry_id) WHERE fiado_entry_id IS NOT NULL;

CREATE OR REPLACE FUNCTION public.lock_fiado_actor(p_tenant uuid, p_user uuid, p_owner boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF p_tenant IS DISTINCT FROM NULLIF(current_setting('app.tenant_id', true), '')::uuid
       OR p_user IS DISTINCT FROM NULLIF(current_setting('app.user_id', true), '')::uuid THEN
        RETURN false;
    END IF;
    PERFORM 1 FROM public.tenants WHERE id = p_tenant AND status = 'active' FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM 1 FROM public.memberships
    WHERE tenant_id = p_tenant AND user_id = p_user AND active
      AND (role = 'owner' OR (NOT p_owner AND role = 'employee' AND can_fiado)) FOR SHARE;
    RETURN FOUND;
END
$$;
REVOKE ALL ON FUNCTION public.lock_fiado_actor(uuid, uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lock_fiado_actor(uuid, uuid, boolean) TO abarpay_app;
COMMIT;
