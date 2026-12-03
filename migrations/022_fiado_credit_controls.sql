BEGIN;
ALTER TABLE public.fiado_drafts
    ADD COLUMN IF NOT EXISTS credit_override_requested boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS requested_due_date date;

ALTER TABLE public.fiado_entries
    ADD COLUMN IF NOT EXISTS requested_due_date date,
    ADD COLUMN IF NOT EXISTS override_reason text,
    ADD COLUMN IF NOT EXISTS override_by uuid,
    ADD COLUMN IF NOT EXISTS override_request_id uuid;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'public.fiado_entries'::regclass
                   AND conname = 'fiado_override_approver') THEN
        ALTER TABLE public.fiado_entries
            ADD CONSTRAINT fiado_override_approver FOREIGN KEY (tenant_id, override_by)
                REFERENCES public.memberships (tenant_id, user_id),
            ADD CONSTRAINT fiado_override_request FOREIGN KEY (tenant_id, override_request_id)
                REFERENCES public.fiado_drafts (tenant_id, id),
            ADD CONSTRAINT fiado_override_audit CHECK (
                (override_by IS NULL AND override_reason IS NULL AND override_request_id IS NULL) OR
                (kind = 'charge' AND override_by IS NOT NULL AND override_reason IS NOT NULL
                 AND length(btrim(override_reason)) BETWEEN 1 AND 300
                 AND (override_request_id IS NULL OR override_request_id = id))
            );
    END IF;
END
$$;
CREATE INDEX IF NOT EXISTS fiado_pending_override_by_customer
    ON public.fiado_drafts (tenant_id, customer_id, created_at, id)
    WHERE credit_override_requested AND status = 'pending';
COMMIT;
