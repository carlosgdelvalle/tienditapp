BEGIN;

-- Managed PostgreSQL owners may lack BYPASSRLS. Grant the existing SECURITY
-- DEFINER functions access as their owner without changing the service role.
DO $$
DECLARE
    relation record;
BEGIN
    IF current_user = 'abarpay_app' OR pg_has_role('abarpay_app', current_user, 'MEMBER') THEN
        RAISE EXCEPTION 'apply as the separate schema owner';
    END IF;
    FOR relation IN
        SELECT n.nspname, c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('public', 'owner_auth') AND c.relkind = 'r'
          AND c.relrowsecurity AND c.relowner = current_user::regrole
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS schema_owner_access ON %I.%I',
                       relation.nspname, relation.relname);
        EXECUTE format('CREATE POLICY schema_owner_access ON %I.%I TO %I USING (true) WITH CHECK (true)',
                       relation.nspname, relation.relname, current_user);
    END LOOP;
END $$;

COMMIT;
