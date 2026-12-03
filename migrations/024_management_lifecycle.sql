BEGIN;

ALTER TABLE owner_auth.management_audit
    ADD COLUMN IF NOT EXISTS previous_status text,
    ADD COLUMN IF NOT EXISTS new_status text,
    ADD COLUMN IF NOT EXISTS request_key uuid;
CREATE UNIQUE INDEX IF NOT EXISTS management_lifecycle_request
    ON owner_auth.management_audit (tenant_id,request_key) WHERE request_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS management_lifecycle_timeline
    ON owner_auth.management_audit (tenant_id,created_at,id) WHERE new_status IS NOT NULL;

ALTER TABLE public.sales
    ADD COLUMN IF NOT EXISTS lifecycle_late boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS pey_last_failure_at timestamptz,
    ADD COLUMN IF NOT EXISTS pey_last_success_at timestamptz;
CREATE INDEX IF NOT EXISTS lifecycle_late_sales ON public.sales (tenant_id,occurred_at,id) WHERE lifecycle_late;

-- Ordinary merchant settings may update the name. Lifecycle status changes use
-- the audited transition function below.
REVOKE UPDATE, DELETE ON public.tenants FROM abarpay_app;
GRANT UPDATE(name) ON public.tenants TO abarpay_app;

CREATE OR REPLACE FUNCTION owner_auth.change_tenant_status(
    p_tenant uuid, p_staff text, p_key uuid, p_previous text, p_new text, p_reason text
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    current_status text;
    saved owner_auth.management_audit%ROWTYPE;
    happened timestamptz;
    transition text;
BEGIN
    SELECT status INTO current_status FROM public.tenants WHERE id=p_tenant FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('error','missing'); END IF;
    SELECT * INTO saved FROM owner_auth.management_audit WHERE tenant_id=p_tenant AND request_key=p_key;
    IF FOUND THEN
        IF ROW(saved.staff_id,saved.previous_status,saved.new_status,saved.reason)
           IS DISTINCT FROM ROW(p_staff,p_previous,p_new,p_reason) THEN
            RETURN jsonb_build_object('error','reused');
        END IF;
        RETURN jsonb_build_object('status',saved.new_status,'changedAt',saved.created_at);
    END IF;
    IF current_status IS DISTINCT FROM p_previous THEN RETURN jsonb_build_object('error','changed'); END IF;
    transition := CASE
        WHEN current_status='active' AND p_new='suspended' THEN 'tenant_suspended'
        WHEN current_status='suspended' AND p_new='active' THEN 'tenant_reactivated'
        WHEN current_status IN ('active','suspended') AND p_new='closed' THEN 'tenant_closed'
        ELSE NULL END;
    IF transition IS NULL OR nullif(btrim(p_reason),'') IS NULL OR length(p_reason)>300 THEN
        RETURN jsonb_build_object('error','invalid');
    END IF;
    happened := clock_timestamp();
    UPDATE public.tenants SET status=p_new WHERE id=p_tenant;
    INSERT INTO owner_auth.management_audit
        (staff_id,tenant_id,action,reason,created_at,previous_status,new_status,request_key)
    VALUES(p_staff,p_tenant,transition,p_reason,happened,p_previous,p_new,p_key);
    RETURN jsonb_build_object('status',p_new,'changedAt',happened);
END
$$;
REVOKE ALL ON FUNCTION owner_auth.change_tenant_status(uuid,text,uuid,text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.change_tenant_status(uuid,text,uuid,text,text,text) TO abarpay_app;

CREATE OR REPLACE FUNCTION public.lock_commercial_tenant(p_tenant uuid)
RETURNS text LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT status FROM public.tenants WHERE id=p_tenant FOR SHARE;
$$;
REVOKE ALL ON FUNCTION public.lock_commercial_tenant(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lock_commercial_tenant(uuid) TO abarpay_app;

CREATE OR REPLACE FUNCTION public.offline_sale_lifecycle(p_tenant uuid, p_occurred timestamptz)
RETURNS TABLE(was_active boolean, late boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT COALESCE(
        (SELECT a.new_status FROM owner_auth.management_audit a
         WHERE a.tenant_id=t.id AND a.new_status IS NOT NULL AND a.created_at<=p_occurred
         ORDER BY a.created_at DESC,a.id DESC LIMIT 1),
        (SELECT a.previous_status FROM owner_auth.management_audit a
         WHERE a.tenant_id=t.id AND a.new_status IS NOT NULL ORDER BY a.created_at,a.id LIMIT 1),
        t.status)='active',
        EXISTS (SELECT FROM owner_auth.management_audit a
                WHERE a.tenant_id=t.id AND a.new_status IN ('suspended','closed') AND a.created_at>p_occurred)
    FROM public.tenants t WHERE t.id=p_tenant
      AND t.id=NULLIF(current_setting('app.tenant_id',true),'')::uuid;
$$;
REVOKE ALL ON FUNCTION public.offline_sale_lifecycle(uuid,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.offline_sale_lifecycle(uuid,timestamptz) TO abarpay_app;

-- The individual leases remain private to their user. Operations only reads
-- the latest issuance time for the selected business. The function owner on
-- managed PostgreSQL may also be subject to forced row-level security.
DROP POLICY IF EXISTS cash_offline_leases_management ON public.cash_offline_leases;
CREATE POLICY cash_offline_leases_management ON public.cash_offline_leases
    FOR SELECT TO CURRENT_USER
    USING (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid);

CREATE OR REPLACE FUNCTION owner_auth.latest_offline_lease()
RETURNS timestamptz LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT max(issued_at) FROM public.cash_offline_leases
    WHERE tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid;
$$;
REVOKE ALL ON FUNCTION owner_auth.latest_offline_lease() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.latest_offline_lease() TO abarpay_app;

-- Serialize both invitation types with lifecycle changes, including a race
-- between an earlier permission check and acceptance.
CREATE OR REPLACE FUNCTION public.guard_invitation_tenant()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP='UPDATE' THEN
        IF NEW.accepted_at IS NOT DISTINCT FROM OLD.accepted_at THEN RETURN NEW; END IF;
    END IF;
    IF public.lock_commercial_tenant(NEW.tenant_id) IS DISTINCT FROM 'active' THEN
        RAISE insufficient_privilege USING MESSAGE='Tenant cannot issue or accept invitations';
    END IF;
    RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS guard_invitation_tenant ON public.invites;
CREATE TRIGGER guard_invitation_tenant BEFORE INSERT OR UPDATE OF accepted_at ON public.invites
    FOR EACH ROW EXECUTE FUNCTION public.guard_invitation_tenant();
DROP TRIGGER IF EXISTS guard_invitation_tenant ON owner_auth.employee_enrollments;
CREATE TRIGGER guard_invitation_tenant BEFORE INSERT OR UPDATE OF accepted_at ON owner_auth.employee_enrollments
    FOR EACH ROW EXECUTE FUNCTION public.guard_invitation_tenant();

COMMIT;
