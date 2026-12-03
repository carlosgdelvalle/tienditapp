BEGIN;

ALTER TABLE public.support_tickets
    ADD COLUMN IF NOT EXISTS subject text,
    ADD COLUMN IF NOT EXISTS category text CHECK (category IN ('access','payment','inventory','purchases')),
    ADD COLUMN IF NOT EXISTS severity text NOT NULL DEFAULT 'normal' CHECK (severity IN ('urgent','high','normal')),
    ADD COLUMN IF NOT EXISTS assigned_staff_id text,
    ADD COLUMN IF NOT EXISTS version bigint NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS public.support_ticket_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL,
    ticket_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('reply','note','assignment','severity','resolve','reopen','access')),
    actor_type text NOT NULL CHECK (actor_type IN ('owner','staff')),
    actor_id text NOT NULL,
    message text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (tenant_id,ticket_id) REFERENCES public.support_tickets(tenant_id,id)
);
CREATE INDEX IF NOT EXISTS support_events_ticket ON public.support_ticket_events (tenant_id,ticket_id,id);

CREATE TABLE IF NOT EXISTS public.support_intents (
    tenant_id uuid NOT NULL REFERENCES public.tenants(id),
    actor_type text NOT NULL,
    actor_id text NOT NULL,
    request_key uuid NOT NULL,
    payload jsonb NOT NULL,
    outcome jsonb NOT NULL,
    PRIMARY KEY (tenant_id,actor_type,actor_id,request_key)
);

ALTER TABLE public.sales ADD COLUMN IF NOT EXISTS pey_check_token uuid,
    ADD COLUMN IF NOT EXISTS pey_check_until timestamptz,
    ADD COLUMN IF NOT EXISTS pey_manual_at timestamptz,
    ADD COLUMN IF NOT EXISTS pey_lookup_success_at timestamptz,
    ADD COLUMN IF NOT EXISTS pey_qr_available_at timestamptz;

CREATE TABLE IF NOT EXISTS public.pey_review_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL,
    sale_id uuid NOT NULL,
    attempt_id uuid NOT NULL,
    actor_type text NOT NULL CHECK (actor_type IN ('owner','staff','mobile')),
    actor_id text NOT NULL,
    reason text,
    outcome text NOT NULL CHECK (outcome IN ('attempted','confirmed','no_payment','discrepancy','provider_unavailable','recently_checked','unavailable')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (tenant_id,sale_id) REFERENCES public.sales(tenant_id,id),
    UNIQUE (tenant_id,attempt_id,outcome)
);
CREATE INDEX IF NOT EXISTS pey_review_events_sale ON public.pey_review_events (tenant_id,sale_id,id);

DO $$
DECLARE name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['support_ticket_events','support_intents','pey_review_events'] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY',name);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY',name);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON public.%I',name);
        EXECUTE format($policy$CREATE POLICY tenant_isolation ON public.%I
            USING (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)
            WITH CHECK (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)$policy$,name);
        EXECUTE format('REVOKE ALL ON public.%I FROM PUBLIC, abarpay_app',name);
    END LOOP;
END $$;
GRANT SELECT, INSERT ON public.support_ticket_events,public.support_intents,public.pey_review_events TO abarpay_app;

-- Only the function owner can read across tenants. The callable projection contains queue metadata only.
DROP POLICY IF EXISTS support_queue_projection ON public.support_tickets;
CREATE POLICY support_queue_projection ON public.support_tickets FOR SELECT TO CURRENT_USER USING (true);
CREATE OR REPLACE FUNCTION public.operations_support_queue(
    p_tenant uuid,p_category text,p_status text,p_severity text,p_staff text,p_query text,p_limit integer,p_offset integer
) RETURNS TABLE (tenant_id uuid,id uuid,business text,category text,severity text,status text,assignee text,created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT t.tenant_id,t.id,b.name,t.category,t.severity,t.status,t.assigned_staff_id,t.created_at
    FROM public.support_tickets t JOIN public.tenants b ON b.id=t.tenant_id
    WHERE (p_tenant IS NULL OR t.tenant_id=p_tenant)
      AND (p_category IS NULL OR coalesce(t.category,'uncategorized')=p_category)
      AND (p_status IS NULL OR CASE WHEN t.status='resolved' THEN 'resolved'
            WHEN t.assigned_staff_id IS NOT NULL THEN 'assigned' ELSE 'pending' END=p_status)
      AND (p_severity IS NULL OR t.severity=p_severity)
      AND (p_staff IS NULL OR t.assigned_staff_id=p_staff)
      AND (p_query IS NULL OR strpos(lower(b.name),lower(p_query))>0)
    ORDER BY CASE t.severity WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,t.created_at,t.id
    LIMIT greatest(0,least(p_limit,101)) OFFSET greatest(0,p_offset);
$$;
REVOKE ALL ON FUNCTION public.operations_support_queue(uuid,text,text,text,text,text,integer,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.operations_support_queue(uuid,text,text,text,text,text,integer,integer) TO abarpay_app;

COMMIT;
