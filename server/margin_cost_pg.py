"""Private sale-line cost capture within checkout's product locks."""

from decimal import Decimal, ROUND_HALF_UP


def snapshot_line_cost(cur, tenant, item, product, quantity, unit, *, occurred_at=None, oversold=False):
    revision = product["stock_revision"]
    cur.execute(
        """SELECT stock_revision,unit,tracked,stock_milli,unit_cost_cents
           FROM product_cost_history WHERE tenant_id=%s AND product_id=%s
             AND (%s::timestamptz IS NULL OR effective_at<=%s)
           ORDER BY stock_revision DESC LIMIT 1""",
        (tenant, product["id"], occurred_at, occurred_at),
    )
    basis = cur.fetchone()
    status, reason = "unknown", "unpriced_stock"
    if oversold:
        status, reason = "conflict", "stock_shortage"
    elif occurred_at is not None:
        cur.execute(
            """SELECT EXISTS (
                 SELECT FROM product_cost_history next
                 LEFT JOIN product_cost_history previous
                   ON (previous.tenant_id,previous.product_id,previous.stock_revision)
                    = (next.tenant_id,next.product_id,next.stock_revision-1)
                 WHERE next.tenant_id=%s AND next.product_id=%s
                   AND next.effective_at>=date_trunc('second',%s::timestamptz)
                   AND next.effective_at<date_trunc('second',%s::timestamptz)+interval '1 second'
                   AND (next.unit,next.tracked,next.unit_cost_cents)
                    IS DISTINCT FROM (previous.unit,previous.tracked,previous.unit_cost_cents)
               ) AS ambiguous""",
            (tenant, product["id"], occurred_at, occurred_at),
        )
        if cur.fetchone()["ambiguous"]:
            status, reason = "conflict", "ambiguous_cost_time"
        elif basis and (basis["unit"] != unit or (basis["tracked"] and basis["stock_milli"] < quantity)):
            status, reason = "conflict", "historical_stock"
        else:
            cur.execute(
                """SELECT min(stock_revision) AS first,max(stock_revision) AS last,count(*) AS versions
                   FROM product_cost_history WHERE tenant_id=%s AND product_id=%s
                     AND stock_revision BETWEEN %s AND %s""",
                (tenant, product["id"], basis["stock_revision"] if basis else revision, revision),
            )
            chain = cur.fetchone()
            if basis and (chain["last"] != revision or chain["versions"] != revision - chain["first"] + 1):
                basis, reason = None, "revision_gap"

    if status != "conflict":
        if occurred_at is None and (product["kind"] != "producto" or product["unlimited_stock"]):
            reason = "untracked"
        elif basis and occurred_at is None and basis["stock_revision"] != revision:
            basis, reason = None, "revision_gap"
        elif basis and not basis["tracked"]:
            reason = "untracked"
        elif basis and basis["unit_cost_cents"] is not None:
            status, reason = "known", "weighted_average"

    unit_cost = basis["unit_cost_cents"] if status == "known" else None
    line_cost = (int((unit_cost * quantity / 1000).quantize(Decimal(1), rounding=ROUND_HALF_UP))
                 if unit_cost is not None else None)
    cur.execute(
        """INSERT INTO sale_item_costs
           (tenant_id,sale_item_id,product_id,basis_revision,status,reason,unit_cost_cents,line_cost_cents)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (tenant, item, product["id"], basis["stock_revision"] if basis else None,
         status, reason, unit_cost, line_cost),
    )
