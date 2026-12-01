BEGIN;

CREATE TABLE IF NOT EXISTS owner_auth.private_enrollments (
    code_hash text PRIMARY KEY CHECK (code_hash ~ '^[0-9a-f]{64}$'),
    user_id uuid NOT NULL REFERENCES public.users(id),
    expires_at timestamptz NOT NULL,
    used_at timestamptz
);
GRANT SELECT ON owner_auth.private_enrollments TO abarpay_app;
GRANT UPDATE (used_at) ON owner_auth.private_enrollments TO abarpay_app;

COMMIT;
