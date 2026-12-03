BEGIN;
ALTER TABLE public.receipt_lines
    ADD COLUMN IF NOT EXISTS damaged_milli integer NOT NULL DEFAULT 0;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_constraint WHERE conname='receipt_line_damage_range' AND conrelid='public.receipt_lines'::regclass
    ) THEN
        ALTER TABLE public.receipt_lines ADD CONSTRAINT receipt_line_damage_range
            CHECK (damaged_milli >= 0 AND damaged_milli <= qty_milli);
    END IF;
END
$$;
COMMIT;
