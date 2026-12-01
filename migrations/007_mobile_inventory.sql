BEGIN;

ALTER TABLE products ADD COLUMN IF NOT EXISTS stock_revision bigint NOT NULL DEFAULT 0;

CREATE OR REPLACE FUNCTION advance_stock_revision() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.stock_revision := OLD.stock_revision +
        CASE WHEN (NEW.stock_milli, NEW.unit, NEW.kind, NEW.unlimited_stock)
                   IS DISTINCT FROM
                   (OLD.stock_milli, OLD.unit, OLD.kind, OLD.unlimited_stock)
             THEN 1 ELSE 0 END;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS product_stock_revision ON products;
CREATE TRIGGER product_stock_revision BEFORE UPDATE ON products
    FOR EACH ROW EXECUTE FUNCTION advance_stock_revision();

CREATE TABLE IF NOT EXISTS inventory_intents (
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    id uuid NOT NULL,
    actor_id uuid NOT NULL,
    payload jsonb NOT NULL,
    status integer NOT NULL,
    result jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, actor_id) REFERENCES memberships (tenant_id, user_id)
);
CREATE TABLE IF NOT EXISTS inventory_cases (
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    product_id uuid NOT NULL,
    movement_id uuid,
    operation_id uuid,
    observed_milli integer,
    expected_revision bigint,
    actor_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    resolved_by uuid,
    resolution_reason text,
    resolution_movement_id uuid,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, movement_id),
    FOREIGN KEY (tenant_id, product_id) REFERENCES products (tenant_id, id),
    FOREIGN KEY (tenant_id, movement_id) REFERENCES inventory_movements (tenant_id, id),
    FOREIGN KEY (tenant_id, resolution_movement_id) REFERENCES inventory_movements (tenant_id, id),
    FOREIGN KEY (tenant_id, actor_id) REFERENCES memberships (tenant_id, user_id),
    FOREIGN KEY (tenant_id, resolved_by) REFERENCES memberships (tenant_id, user_id)
);
CREATE INDEX IF NOT EXISTS inventory_case_open_product
    ON inventory_cases (tenant_id, product_id) WHERE resolved_at IS NULL;
CREATE INDEX IF NOT EXISTS inventory_product_history
    ON inventory_movements (tenant_id, product_id, created_at DESC, id DESC);

INSERT INTO inventory_cases (tenant_id, product_id, movement_id, actor_id, created_at)
SELECT tenant_id, product_id, id, employee_id, created_at
FROM inventory_movements WHERE reason = 'sale_oversell'
ON CONFLICT (tenant_id, movement_id) DO NOTHING;

CREATE OR REPLACE FUNCTION track_inventory_oversell() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO inventory_cases (tenant_id, product_id, movement_id, actor_id, created_at)
    VALUES (NEW.tenant_id, NEW.product_id, NEW.id, NEW.employee_id, NEW.created_at);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS inventory_oversell_case ON inventory_movements;
CREATE TRIGGER inventory_oversell_case AFTER INSERT ON inventory_movements
    FOR EACH ROW WHEN (NEW.reason = 'sale_oversell') EXECUTE FUNCTION track_inventory_oversell();

ALTER TABLE inventory_intents ENABLE ROW LEVEL SECURITY;
ALTER TABLE inventory_intents FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS inventory_intents_tenant_isolation ON inventory_intents;
CREATE POLICY inventory_intents_tenant_isolation ON inventory_intents
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
ALTER TABLE inventory_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE inventory_cases FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS inventory_cases_tenant_isolation ON inventory_cases;
CREATE POLICY inventory_cases_tenant_isolation ON inventory_cases
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
REVOKE UPDATE, DELETE ON inventory_intents FROM abarpay_app;
GRANT SELECT, INSERT ON inventory_intents TO abarpay_app;
REVOKE DELETE ON inventory_cases FROM abarpay_app;
GRANT SELECT, INSERT, UPDATE ON inventory_cases TO abarpay_app;
-- Keep revocation and an inventory write in the same lock order.
CREATE OR REPLACE FUNCTION inventory_actor_role(p_tenant uuid, p_lock boolean)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    actor_role text;
BEGIN
    IF p_tenant IS DISTINCT FROM NULLIF(current_setting('app.tenant_id', true), '')::uuid THEN
        RETURN NULL;
    END IF;
    IF p_lock THEN
        PERFORM 1 FROM public.tenants t WHERE t.id = p_tenant AND t.status = 'active' FOR SHARE;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        SELECT m.role INTO actor_role FROM public.memberships m
        WHERE m.tenant_id = p_tenant AND m.user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
          AND m.active AND (m.role = 'owner' OR m.can_inventory) FOR SHARE;
    ELSE
        IF NOT EXISTS (SELECT 1 FROM public.tenants t WHERE t.id = p_tenant AND t.status = 'active') THEN
            RETURN NULL;
        END IF;
        SELECT m.role INTO actor_role FROM public.memberships m
        WHERE m.tenant_id = p_tenant AND m.user_id = NULLIF(current_setting('app.user_id', true), '')::uuid
          AND m.active AND (m.role = 'owner' OR m.can_inventory);
    END IF;
    RETURN actor_role;
END;
$$;
CREATE OR REPLACE FUNCTION inventory_actor_name(p_tenant uuid, p_user uuid)
RETURNS text LANGUAGE sql SECURITY DEFINER STABLE SET search_path = pg_catalog, public AS $$
    SELECT NULLIF(u.name, '') FROM public.users u
    JOIN public.memberships m ON m.user_id = u.id
    WHERE m.tenant_id = p_tenant AND u.id = p_user
      AND public.inventory_actor_role(p_tenant, false) IS NOT NULL
$$;
REVOKE ALL ON FUNCTION inventory_actor_role(uuid, boolean), inventory_actor_name(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION inventory_actor_role(uuid, boolean), inventory_actor_name(uuid, uuid) TO abarpay_app;
COMMIT;
