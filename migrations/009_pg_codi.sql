BEGIN;
ALTER TABLE sales ADD COLUMN IF NOT EXISTS pey_bank_account_id text;
ALTER TABLE sales ADD COLUMN IF NOT EXISTS pey_qr_image text;
ALTER TABLE sales ADD COLUMN IF NOT EXISTS pey_intent jsonb;
ALTER TABLE sales ADD COLUMN IF NOT EXISTS pey_last_checked_at timestamptz;
COMMIT;
