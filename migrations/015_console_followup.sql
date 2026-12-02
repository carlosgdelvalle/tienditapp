-- Registro explícito de recordatorios compartidos por el dueño.
BEGIN;

CREATE TABLE IF NOT EXISTS public.fiado_reminders (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id),
    id uuid NOT NULL,
    customer_id uuid NOT NULL,
    employee_id uuid NOT NULL,
    sent_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, customer_id) REFERENCES public.fiado_customers(tenant_id, id),
    FOREIGN KEY (tenant_id, employee_id) REFERENCES public.memberships(tenant_id, user_id)
);

CREATE INDEX IF NOT EXISTS fiado_reminders_customer
    ON public.fiado_reminders (tenant_id, customer_id, sent_at DESC, id DESC);

ALTER TABLE public.fiado_reminders ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.fiado_reminders FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS fiado_reminders_tenant_isolation ON public.fiado_reminders;
CREATE POLICY fiado_reminders_tenant_isolation ON public.fiado_reminders
USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT ON public.fiado_reminders TO abarpay_app;

CREATE OR REPLACE FUNCTION owner_auth.tenant_employee_linked(p_tenant uuid)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT EXISTS (
        SELECT FROM public.memberships m
        JOIN owner_auth.credentials c ON c.user_id = m.user_id
        JOIN public.devices d ON d.user_id = c.user_id AND d.device_id = c.device_id::text
        WHERE m.tenant_id = p_tenant AND m.role = 'employee' AND m.active AND NOT d.revoked
    )
$$;
REVOKE ALL ON FUNCTION owner_auth.tenant_employee_linked(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.tenant_employee_linked(uuid) TO abarpay_app;

COMMIT;
