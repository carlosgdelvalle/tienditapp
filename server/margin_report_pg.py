"""Tenant-scoped gross merchandise margin and CSV for entitled owners."""

import csv
import io
from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response

from .auth_routes import SessionContext, require_export_owner
from .owner_operations_pg import _spreadsheet_cell, _transaction, report_calendar, report_period

router = APIRouter(prefix="/api/owner/margin-report")
CSV_LIMIT = 10_000

_ROWS = """
WITH scoped_sales AS (
    SELECT s.*, coalesce(s.paid_at,s.occurred_at,s.created_at) AS at,
           (s.status='paid_cash' OR
            (s.codi_provenance='commercial' AND s.charged_cents=s.total_cents)) AS commercial
    FROM sales s
    WHERE s.status IN ('paid_cash','paid_pey')
      AND (s.status='paid_cash' OR EXISTS (
          SELECT FROM payments p WHERE (p.tenant_id,p.sale_id)=(s.tenant_id,s.id)
             AND p.applied AND p.method='pey' AND p.amount_cents=s.charged_cents
      ))
      AND coalesce(s.paid_at,s.occurred_at,s.created_at) >= %(start)s
      AND coalesce(s.paid_at,s.occurred_at,s.created_at) < %(stop)s
      AND (%(employee)s::uuid IS NULL OR s.employee_id=%(employee)s)
      AND (%(method)s::text IS NULL OR s.payment_method=%(method)s)
), classified AS (
    SELECT i.id,s.id AS "saleId",s.at AS "occurredAt",s.payment_method AS method,s.employee_id,
           i.name,i.unit,i.qty_milli AS "quantityMilli",i.line_total_cents AS "netCents",
           c.line_cost_cents,
           CASE WHEN EXISTS (
               SELECT FROM inventory_movements m WHERE m.tenant_id=s.tenant_id AND m.sale_id=s.id
                   AND m.product_id=i.product_id AND m.reason='sale_oversell'
           ) THEN 'stock_shortage' ELSE coalesce(c.reason,'no_snapshot') END AS reason,
           coalesce(c.status,'unknown') AS captured_status
    FROM scoped_sales s JOIN sale_items i ON (i.tenant_id,i.sale_id)=(s.tenant_id,s.id)
    LEFT JOIN sale_item_costs c ON (c.tenant_id,c.sale_item_id)=(i.tenant_id,i.id)
    WHERE s.commercial IS TRUE AND (%(product)s::uuid IS NULL OR i.product_id=%(product)s)
), lines AS (
    SELECT id,"saleId","occurredAt",method,employee_id,name,unit,"quantityMilli","netCents",reason,
           CASE WHEN reason='stock_shortage' THEN 'conflict' ELSE captured_status END AS status,
           CASE WHEN captured_status='known' AND reason<>'stock_shortage' THEN line_cost_cents END AS "costCents"
    FROM classified
), other_codi AS (
    SELECT s.id AS "saleId",s.at AS "occurredAt",s.employee_id,s.charged_cents AS "chargedCents",
           s.total_cents AS "ticketCents",CASE WHEN s.codi_provenance='demo' THEN 'demo' ELSE 'unclassified' END AS status
    FROM scoped_sales s
    WHERE s.commercial IS NOT TRUE
      AND (%(product)s::uuid IS NULL OR EXISTS (
          SELECT FROM sale_items i WHERE (i.tenant_id,i.sale_id)=(s.tenant_id,s.id) AND i.product_id=%(product)s
      ))
)
"""
STATUS = {"known": "Con costo", "unknown": "Sin costo", "conflict": "Conflicto de inventario",
          "demo": "CoDi de prueba", "unclassified": "CoDi sin clasificar"}
REASON = {"weighted_average": "Costo promedio ponderado", "unpriced_stock": "Existencia sin costo documentado",
          "no_snapshot": "Venta sin costo histórico", "untracked": "Artículo sin inventario con costo",
          "revision_gap": "Historial de costo incompleto", "stock_shortage": "Faltante en inventario",
          "historical_stock": "La existencia o unidad histórica no coincide",
          "ambiguous_cost_time": "Cambio de costo durante el segundo registrado"}


def _enabled(request):
    return getattr(request.app.state, "margin_reporting", True)


@router.get("/access")
def margin_access(request: Request, owner: SessionContext = Depends(require_export_owner)):
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        zone, today = report_calendar(cur, owner.tenant_id)
        cur.execute("""SELECT starts_on,ends_on FROM margin_pilot_grants
                       WHERE tenant_id=%s ORDER BY starts_on,ends_on""", (owner.tenant_id,))
        periods = cur.fetchall() if _enabled(request) else []
        products, employees = [], []
        if periods:
            cur.execute("SELECT id,name FROM products WHERE tenant_id=%s ORDER BY lower(name),id", (owner.tenant_id,))
            products = cur.fetchall()
            cur.execute("""SELECT user_id AS id,coalesce(nullif(name,''),nullif(email,''),'Integrante') AS name
                           FROM public.list_tenant_members(%s) ORDER BY name,user_id""", (owner.tenant_id,))
            employees = cur.fetchall()
    return JSONResponse(jsonable_encoder({"timezone": zone.key, "today": today, "periods": periods,
                        "products": products, "employees": employees}), headers={"Cache-Control": "no-store"})


def _ratio(numerator, denominator):
    return round(100 * numerator / denominator, 2) if denominator else None


@router.get("")
def margin_report(
    request: Request, owner: SessionContext = Depends(require_export_owner),
    start: date | None = None, end: date | None = None, employee: UUID | None = None, product: UUID | None = None,
    method: Literal["cash", "codi"] | None = None, output: Literal["json", "csv"] = "json",
    limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=2147483647),
):
    if not _enabled(request):
        raise HTTPException(404, "El reporte de margen no está disponible.")
    with _transaction(request, owner.tenant_id, owner.user_id, snapshot=True) as cur:
        zone, today = report_calendar(cur, owner.tenant_id)
        start = start or end or today
        end = end or start
        first, stop = report_period(start, end, zone)
        cur.execute("""SELECT NOT EXISTS (
            SELECT FROM generate_series(0,%s) AS days(n) WHERE NOT EXISTS (
                SELECT FROM margin_pilot_grants g WHERE g.tenant_id=%s
                    AND %s::date+days.n BETWEEN g.starts_on AND g.ends_on
            )) AS permitted""", ((end-start).days, owner.tenant_id, start))
        if not cur.fetchone()["permitted"]:
            raise HTTPException(403, "El reporte de margen no está disponible para todo el periodo seleccionado.")
        parameters = {"start": first, "stop": stop,
                      "employee": employee, "product": product, "method": "pey" if method == "codi" else method,
                      "tenant": owner.tenant_id}
        cur.execute(_ROWS + """
            SELECT status,count(*) AS count,sum("netCents")::bigint AS sales,sum("costCents")::bigint AS cost
            FROM lines GROUP BY status""", parameters)
        groups = {r["status"]: r for r in cur.fetchall()}
        known = groups.get("known", {"count": 0, "sales": 0, "cost": None})
        count = sum(row["count"] for row in groups.values())
        sales = sum(row["sales"] for row in groups.values())
        margin = known["sales"]-known["cost"] if known["cost"] is not None else None
        totals = {"salesCents": sales, "coveredSalesCents": known["sales"], "costCents": known["cost"],
                  "marginCents": margin, "marginPercent": _ratio(margin or 0, known["sales"]),
                  "unknownSalesCents": groups.get("unknown", {}).get("sales", 0),
                  "conflictSalesCents": groups.get("conflict", {}).get("sales", 0), "coveredLines": known["count"],
                  "totalLines": count, "amountCoveragePercent": _ratio(known["sales"],sales),
                  "lineCoveragePercent": _ratio(known["count"],count)}
        cur.execute(_ROWS + """SELECT status,count(*) AS count,sum("chargedCents")::bigint AS "chargedCents",
                                   sum("ticketCents")::bigint AS "ticketCents" FROM other_codi GROUP BY status""", parameters)
        codi = {row["status"]: row for row in cur.fetchall()}
        if output == "csv" and count + sum(row["count"] for row in codi.values()) > CSV_LIMIT:
            raise HTTPException(422, "Elige un periodo más corto para exportar hasta 10,000 registros.")
        parameters.update(limit=CSV_LIMIT if output == "csv" else limit, offset=offset if output == "json" else 0)
        cur.execute(_ROWS + """
            SELECT *,inventory_actor_name(%(tenant)s,employee_id) AS employee,
                   "netCents"-"costCents" AS "marginCents"
            FROM lines ORDER BY "occurredAt" DESC,id LIMIT %(limit)s OFFSET %(offset)s""", parameters)
        rows = cur.fetchall()
        cur.execute(_ROWS + """
            SELECT *,inventory_actor_name(%(tenant)s,employee_id) AS employee
            FROM other_codi ORDER BY "occurredAt" DESC,"saleId" LIMIT %(limit)s OFFSET %(offset)s""", parameters)
        codi_rows = cur.fetchall()
    for row in [*rows, *codi_rows]:
        row["occurredAt"] = row["occurredAt"].astimezone(zone).isoformat()
    for row in rows:
        row["costReason"] = REASON[row["reason"]]
    if output == "csv":
        return _csv(start, end, rows, codi_rows, totals, codi)
    return JSONResponse(jsonable_encoder({
        "start": start, "end": end, "timezone": zone.key, "totals": totals, "items": rows,
        "otherCodi": codi, "otherCodiItems": codi_rows,
        "hasMore": offset + limit < max(count, sum(row["count"] for row in codi.values())),
    }), headers={"Cache-Control": "no-store"})


def _csv(start, end, rows, codi_rows, totals, codi):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Folio", "Fecha local", "Método", "Empleado", "Artículo", "Unidad", "Cantidad en milésimas",
                     "Venta en centavos MXN", "Estado", "Motivo", "Costo en centavos MXN", "Margen en centavos MXN"])
    for row in rows:
        writer.writerow([row["saleId"], row["occurredAt"], "Efectivo" if row["method"] == "cash" else "CoDi",
                         _spreadsheet_cell(row["employee"]), _spreadsheet_cell(row["name"]),
                         _spreadsheet_cell(row["unit"]), row["quantityMilli"], row["netCents"], STATUS[row["status"]],
                         REASON[row["reason"]], row["costCents"], row["marginCents"]])
    writer.writerow([])
    writer.writerow(["Folio CoDi separado", "Fecha local", "Estado", "Empleado",
                     "Cargo verificado en centavos MXN", "Mercancía en centavos MXN"])
    for row in codi_rows:
        writer.writerow([row["saleId"], row["occurredAt"], STATUS[row["status"]], _spreadsheet_cell(row["employee"]),
                         row["chargedCents"], row["ticketCents"]])
    for status, values in codi.items():
        writer.writerow(["Total " + STATUS[status], "", "", "", values["chargedCents"], values["ticketCents"]])
    writer.writerow([])
    for key, label in (
        ("salesCents", "Ventas elegibles en centavos MXN"), ("coveredSalesCents", "Ventas con costo en centavos MXN"),
        ("costCents", "Costo de lo vendido en centavos MXN"), ("marginCents", "Margen bruto en centavos MXN"),
        ("marginPercent", "Margen bruto (%)"), ("unknownSalesCents", "Ventas sin costo en centavos MXN"),
        ("conflictSalesCents", "Conflictos de inventario en centavos MXN"),
        ("amountCoveragePercent", "Cobertura por importe (%)"), ("lineCoveragePercent", "Cobertura por partidas (%)"),
    ):
        writer.writerow([label, totals[key]])
    return Response("\ufeff" + buffer.getvalue(), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="margen-{start}-{end}.csv"', "Cache-Control": "no-store",
    })
