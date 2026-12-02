BEGIN;
ALTER TABLE owner_auth.employee_enrollments ADD COLUMN IF NOT EXISTS replacement_user_id uuid REFERENCES public.users(id);
ALTER TABLE owner_auth.employee_enrollments ADD COLUMN IF NOT EXISTS replaces_device_id uuid;
ALTER TABLE webhook_events ADD COLUMN IF NOT EXISTS sale_id uuid;
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_constraint WHERE conname='webhook_events_sale_tenant_fk' AND conrelid='webhook_events'::regclass) THEN
    ALTER TABLE webhook_events ADD CONSTRAINT webhook_events_sale_tenant_fk
        FOREIGN KEY (tenant_id,sale_id) REFERENCES sales(tenant_id,id);
  END IF;
END $$;
ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS opened_by uuid;
ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS resolved_by uuid;
ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS resolution text;
CREATE TABLE IF NOT EXISTS owner_auth.device_history (
    device_id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES public.users(id)
);
INSERT INTO owner_auth.device_history SELECT device_id, user_id FROM owner_auth.credentials ON CONFLICT DO NOTHING;
GRANT SELECT ON owner_auth.device_history TO abarpay_app;
ALTER TABLE public.cash_offline_leases DROP CONSTRAINT IF EXISTS cash_offline_leases_device_id_fkey;
ALTER TABLE public.cash_offline_leases ADD CONSTRAINT cash_offline_leases_device_id_fkey
    FOREIGN KEY(device_id) REFERENCES owner_auth.device_history(device_id);

CREATE OR REPLACE FUNCTION owner_auth.remember_device()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    INSERT INTO owner_auth.device_history VALUES (NEW.device_id, NEW.user_id) ON CONFLICT DO NOTHING;
    IF NOT EXISTS (SELECT FROM owner_auth.device_history WHERE device_id=NEW.device_id AND user_id=NEW.user_id) THEN
        RAISE EXCEPTION 'device already used' USING ERRCODE='23505';
    END IF;
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION owner_auth.remember_device() FROM PUBLIC;
DROP TRIGGER IF EXISTS remember_device ON owner_auth.credentials;
CREATE TRIGGER remember_device BEFORE INSERT OR UPDATE OF device_id ON owner_auth.credentials
    FOR EACH ROW EXECUTE FUNCTION owner_auth.remember_device();
GRANT UPDATE(device_id) ON owner_auth.credentials TO abarpay_app;
GRANT INSERT ON owner_auth.private_enrollments TO abarpay_app;
GRANT UPDATE(expires_at) ON owner_auth.private_enrollments TO abarpay_app;

CREATE TABLE IF NOT EXISTS owner_auth.management_audit (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    staff_id text NOT NULL,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id),
    action text NOT NULL,
    reason text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
GRANT INSERT, SELECT ON owner_auth.management_audit TO abarpay_app;

CREATE OR REPLACE FUNCTION owner_auth.management_owner(p_tenant uuid)
RETURNS TABLE(user_id uuid, enrolled boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT m.user_id, EXISTS(SELECT FROM owner_auth.credentials c WHERE c.user_id=m.user_id)
    FROM public.memberships m WHERE m.tenant_id=p_tenant AND m.active AND m.role='owner'
    ORDER BY m.created_at LIMIT 1
$$;
REVOKE ALL ON FUNCTION owner_auth.management_owner(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.management_owner(uuid) TO abarpay_app;
CREATE OR REPLACE FUNCTION owner_auth.replaceable_employee(p_tenant uuid,p_user uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT EXISTS (SELECT FROM public.memberships WHERE tenant_id=p_tenant AND user_id=p_user AND role='employee' AND active)
       AND NOT EXISTS (SELECT FROM public.memberships WHERE user_id=p_user AND (tenant_id<>p_tenant OR role='owner'))
$$;
REVOKE ALL ON FUNCTION owner_auth.replaceable_employee(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.replaceable_employee(uuid,uuid) TO abarpay_app;
COMMIT;
