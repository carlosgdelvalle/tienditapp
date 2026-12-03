BEGIN;

ALTER TABLE public.day_tasks
    ADD COLUMN IF NOT EXISTS due_date date,
    ADD COLUMN IF NOT EXISTS completed_at timestamptz,
    ADD COLUMN IF NOT EXISTS completed_by uuid;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.day_tasks'::regclass
                   AND conname='task_completion_matches_assignment') THEN
        ALTER TABLE public.day_tasks ADD CONSTRAINT task_completion_matches_assignment
        CHECK (
            (completed_at IS NULL AND completed_by IS NULL) OR
            (completed_at IS NOT NULL AND completed_by IS NOT NULL
             AND assigned_employee_id IS NOT DISTINCT FROM completed_by)
        );
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS employee_tasks_due ON public.day_tasks
    (tenant_id,assigned_employee_id,due_date,created_at,id)
    WHERE active AND completed_at IS NULL;
CREATE INDEX IF NOT EXISTS employee_tasks_completed ON public.day_tasks
    (tenant_id,assigned_employee_id,completed_at DESC,id)
    WHERE active AND completed_at IS NOT NULL;

CREATE OR REPLACE FUNCTION public.lock_task_employee(p_tenant uuid,p_user uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF p_tenant IS DISTINCT FROM NULLIF(current_setting('app.tenant_id',true),'')::uuid
       OR p_user IS DISTINCT FROM NULLIF(current_setting('app.user_id',true),'')::uuid
       OR public.lock_commercial_tenant(p_tenant) IS DISTINCT FROM 'active' THEN
        RETURN false;
    END IF;
    PERFORM 1 FROM public.memberships
    WHERE tenant_id=p_tenant AND user_id=p_user AND active AND role='employee' FOR SHARE;
    RETURN FOUND;
END
$$;
REVOKE ALL ON FUNCTION public.lock_task_employee(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lock_task_employee(uuid,uuid) TO abarpay_app;

COMMIT;
