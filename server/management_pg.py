"""Read-only operations signals for a single tenant, with explicit coverage."""

from fastapi import HTTPException

from .db_pg import set_tenant_context

_ALERTS = """
WITH events AS (
    SELECT 'codi_review' AS kind,id,created_at AS happened
    FROM sales WHERE payment_method='pey'
      AND (status='por_conciliar' OR (status='creating_qr' AND expires_at<=now())
           OR (status='pending' AND (expires_at<=now() OR %s<>'active')))
    UNION ALL
    SELECT 'pey_failure',id,pey_last_failure_at FROM sales
    WHERE payment_method='pey' AND pey_last_failure_at>=now()-interval '24 hours'
      AND (pey_last_success_at IS NULL OR pey_last_success_at<pey_last_failure_at) AND status<>'paid_pey'
    UNION ALL
    SELECT 'late_offline_sale',id,occurred_at FROM sales WHERE lifecycle_late
    UNION ALL
    SELECT 'pending_receipt',id,created_at FROM receipts
    WHERE status='awaiting_approval' AND created_at<=now()-interval '1 day'
    UNION ALL
    SELECT 'stalled_purchase',o.id,greatest(o.issued_at,o.created_at,max(r.created_at))
    FROM purchase_orders o LEFT JOIN receipts r ON (o.tenant_id,o.id)=(r.tenant_id,r.purchase_order_id)
    WHERE o.status IN ('issued','partial') GROUP BY o.id
    HAVING greatest(o.issued_at,o.created_at,max(r.created_at))<=now()-interval '7 days'
    UNION ALL
    SELECT 'open_support',id,created_at FROM support_tickets
    WHERE status='open' AND created_at<=now()-interval '1 day'
), numbered AS (
    SELECT *, count(*) OVER (PARTITION BY kind) AS total,
              row_number() OVER (PARTITION BY kind ORDER BY happened,id) AS rank
    FROM events
)
SELECT kind,id,happened,total FROM numbered WHERE rank<=5 ORDER BY kind,rank
"""

_RULES = {
    "codi_review": ("sales", "Revisar folios CoDi"),
    "pey_failure": ("pey_requests_24h", "Revisar disponibilidad de PEY y los folios"),
    "late_offline_sale": ("offline_cash_ledger", "Revisar ventas sincronizadas después de suspender o cerrar"),
    "pending_receipt": ("receipts", "Revisar recepciones con más de un día pendientes"),
    "stalled_purchase": ("purchase_orders_and_receipts", "Revisar pedidos abiertos sin avance en siete días"),
    "open_support": ("support_tickets", "Revisar tickets con más de un día abiertos"),
}


def operational_alerts(pool, tenant_id):
    with pool.connection() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        set_tenant_context(conn, tenant_id=str(tenant_id), user_id="")
        tenant = conn.execute("SELECT name,status FROM tenants WHERE id=%s", (tenant_id,)).fetchone()
        if tenant is None:
            raise HTTPException(404, "Comercio no encontrado.")
        name, status = tenant
        rows = conn.execute(_ALERTS, (status,)).fetchall()
        refreshed, lease, pey_success = conn.execute("""SELECT now(),
            owner_auth.latest_offline_lease(),
            (SELECT max(pey_last_success_at) FROM sales WHERE payment_method='pey')
            """).fetchone()
    rules = {kind: {"kind": kind, "source": source, "action": action, "count": 0, "items": []}
             for kind, (source, action) in _RULES.items()}
    for kind, record_id, when, total in rows:
        group = rules[kind]
        group["count"] = total
        group["items"].append({"id": str(record_id), "occurredAt": when.isoformat() if when else None})
    return {
        "name": name, "lastSuccessfulRefreshAt": refreshed.isoformat(), "alerts": list(rules.values()),
        "provider": {"source": "pey_requests", "lastSuccessAt": pey_success.isoformat() if pey_success else None},
        "connectivity": {"status": "unknown", "source": "cash_offline_leases",
                         "lastObservedAt": lease.isoformat() if lease else None},
    }
