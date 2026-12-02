BEGIN;

CREATE TABLE IF NOT EXISTS owner_auth.enrollment_evidence (
    user_id uuid PRIMARY KEY REFERENCES public.users(id),
    recovery_hash text NOT NULL UNIQUE,
    verified_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT ON owner_auth.enrollment_evidence TO abarpay_app;

CREATE TABLE IF NOT EXISTS owner_auth.owner_transfers (
    id uuid PRIMARY KEY,
    new_device_id uuid NOT NULL,
    new_public_key text NOT NULL,
    user_id uuid REFERENCES public.users(id),
    old_device_id uuid,
    tenant_id uuid REFERENCES public.tenants(id),
    assisted boolean NOT NULL,
    verified_by text,
    approved_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    approved_until timestamptz,
    consumed_at timestamptz
);
CREATE INDEX IF NOT EXISTS owner_transfers_created ON owner_auth.owner_transfers(created_at);
GRANT SELECT, INSERT, UPDATE, DELETE ON owner_auth.owner_transfers TO abarpay_app;

CREATE OR REPLACE FUNCTION owner_auth.lock_transfer_owner(p_tenant uuid, p_user uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF p_tenant IS DISTINCT FROM NULLIF(current_setting('app.tenant_id', true), '')::uuid
       OR p_user IS DISTINCT FROM NULLIF(current_setting('app.user_id', true), '')::uuid THEN
        RETURN false;
    END IF;
    PERFORM 1 FROM public.tenants WHERE id=p_tenant AND status='active' FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM 1 FROM public.memberships
        WHERE tenant_id=p_tenant AND user_id=p_user AND role='owner' AND active FOR SHARE;
    RETURN FOUND;
END
$$;
REVOKE ALL ON FUNCTION owner_auth.lock_transfer_owner(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.lock_transfer_owner(uuid, uuid) TO abarpay_app;

-- The same user lock covers browser approval, exchange, session rotation
-- and a device swap. Invalidate approvals throughout the owner's businesses.
CREATE OR REPLACE FUNCTION owner_auth.revoke_browser_approvals(p_user uuid, p_device uuid)
RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    UPDATE public.challenges SET status='denied'
    WHERE approver_user_id=p_user AND approver_device_id=p_device::text AND status='approved'
$$;
REVOKE ALL ON FUNCTION owner_auth.revoke_browser_approvals(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.revoke_browser_approvals(uuid, uuid) TO abarpay_app;
COMMIT;
