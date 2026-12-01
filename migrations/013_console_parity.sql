BEGIN;

ALTER TABLE sales ADD COLUMN IF NOT EXISTS pey_configuration_id uuid;

CREATE TABLE IF NOT EXISTS owner_auth.employee_enrollments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id),
    created_by uuid NOT NULL,
    code_hash text NOT NULL UNIQUE CHECK (code_hash ~ '^[0-9a-f]{64}$'),
    name text NOT NULL,
    can_sell boolean NOT NULL,
    can_fiado boolean NOT NULL,
    can_inventory boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    accepted_at timestamptz,
    accepted_by uuid REFERENCES public.users(id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES public.memberships(tenant_id, user_id)
);

CREATE INDEX IF NOT EXISTS employee_enrollments_tenant_created
    ON owner_auth.employee_enrollments (tenant_id, created_at DESC);
ALTER TABLE owner_auth.employee_enrollments ENABLE ROW LEVEL SECURITY;
ALTER TABLE owner_auth.employee_enrollments FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS employee_enrollments_tenant_isolation ON owner_auth.employee_enrollments;
CREATE POLICY employee_enrollments_tenant_isolation ON owner_auth.employee_enrollments
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
DROP POLICY IF EXISTS schema_owner_access ON owner_auth.employee_enrollments;
CREATE POLICY schema_owner_access ON owner_auth.employee_enrollments TO CURRENT_USER
    USING (true) WITH CHECK (true);
GRANT SELECT, INSERT ON owner_auth.employee_enrollments TO abarpay_app;
GRANT UPDATE (revoked_at, accepted_at, accepted_by) ON owner_auth.employee_enrollments TO abarpay_app;

CREATE OR REPLACE FUNCTION owner_auth.lock_employee_enrollment(p_hash text)
RETURNS SETOF owner_auth.employee_enrollments
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT * FROM owner_auth.employee_enrollments WHERE code_hash = p_hash FOR UPDATE
$$;
REVOKE ALL ON FUNCTION owner_auth.lock_employee_enrollment(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.lock_employee_enrollment(text) TO abarpay_app;

CREATE OR REPLACE FUNCTION owner_auth.tenant_owner_enrolled(p_tenant uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT EXISTS (
        SELECT FROM public.memberships m JOIN owner_auth.credentials c ON c.user_id=m.user_id
        JOIN public.devices d ON d.user_id=c.user_id AND d.device_id=c.device_id::text
        WHERE m.tenant_id=p_tenant AND m.role='owner' AND m.active AND NOT d.revoked
    )
$$;
REVOKE ALL ON FUNCTION owner_auth.tenant_owner_enrolled(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.tenant_owner_enrolled(uuid) TO abarpay_app;

COMMIT;
