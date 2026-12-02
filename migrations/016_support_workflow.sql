BEGIN;

ALTER TABLE public.sales ADD COLUMN IF NOT EXISTS pey_last_verified_at timestamptz;

ALTER TABLE public.support_tickets
    ADD COLUMN IF NOT EXISTS category text NOT NULL DEFAULT 'payments'
        CHECK (category IN ('access', 'payments', 'inventory', 'purchases')),
    ADD COLUMN IF NOT EXISTS severity smallint NOT NULL DEFAULT 2 CHECK (severity BETWEEN 1 AND 3),
    ADD COLUMN IF NOT EXISTS assigned_staff_id text;

CREATE INDEX IF NOT EXISTS support_queue_order
    ON public.support_tickets (status, severity, created_at, id);
CREATE TABLE IF NOT EXISTS public.support_ticket_events (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    ticket_id uuid NOT NULL,
    staff_id text NOT NULL,
    action text NOT NULL CHECK (action IN ('view','assign','prioritize','note','update','resolve','reopen')),
    message text,
    assigned_staff_id text,
    severity smallint CHECK (severity BETWEEN 1 AND 3),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, ticket_id) REFERENCES public.support_tickets(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS support_ticket_events_history
    ON public.support_ticket_events(tenant_id,ticket_id,created_at DESC,id DESC);
ALTER TABLE public.support_ticket_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.support_ticket_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS support_ticket_events_tenant_isolation ON public.support_ticket_events;
CREATE POLICY support_ticket_events_tenant_isolation ON public.support_ticket_events
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT ON public.support_ticket_events TO abarpay_app;

-- Narrow projection for the authenticated Operations queue. Ticket contents
-- remain available only through tenant-scoped queries.
CREATE OR REPLACE FUNCTION owner_auth.support_queue(
    p_status text, p_tenant uuid, p_business text, p_category text, p_severity smallint, p_limit integer, p_offset integer
) RETURNS TABLE (
    id uuid, tenant_id uuid, tenant_name text, category text, severity smallint,
    status text, assigned_staff_id text, created_at timestamptz
)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT t.id,t.tenant_id,n.name,t.category,t.severity,t.status,t.assigned_staff_id,t.created_at
    FROM public.support_tickets t JOIN public.tenants n ON n.id=t.tenant_id
    WHERE t.status=p_status AND (p_tenant IS NULL OR t.tenant_id=p_tenant)
      AND (p_business IS NULL OR strpos(lower(n.name), lower(p_business)) > 0)
      AND (p_category IS NULL OR t.category=p_category) AND (p_severity IS NULL OR t.severity=p_severity)
    ORDER BY t.severity,t.created_at,t.id
    LIMIT LEAST(GREATEST(p_limit, 0), 51) OFFSET GREATEST(p_offset, 0)
$$;
REVOKE ALL ON FUNCTION owner_auth.support_queue(text,uuid,text,text,smallint,integer,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_auth.support_queue(text,uuid,text,text,smallint,integer,integer) TO abarpay_app;

COMMIT;
