BEGIN;

-- Anonymous public landing interest is not tied to a merchant or user.
CREATE TABLE IF NOT EXISTS landing_interest (
    id text PRIMARY KEY,
    interest text NOT NULL,
    utms jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT (id, interest, utms), INSERT (id, interest, utms) ON landing_interest TO abarpay_app;

COMMIT;
