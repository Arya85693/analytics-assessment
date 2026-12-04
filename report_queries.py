"""Thin reporting layer over the verified dbt marts (schema ``analytics``).

Every function is a filter-and-aggregate over a canonical mart, with the same semantics
as the labeled queries in ``metrics_definitions.sql``. No transaction classification or
KPI definition lives here: eligibility, revenue, orders, retention membership and the
canonical product descriptions are all computed by dbt.

All selections are bound as SQL parameters. Country values are additionally checked
against the countries present in the marts before use.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

import pipeline

SCHEMA = "analytics"
ALL_COUNTRIES = "All Countries"

# Marts the dashboard reads, and what each one powers. dim_products is not read
# directly: product_revenue already carries its canonical description.
REQUIRED_MODELS: dict[str, str] = {
    "monthly_revenue": "filters, net revenue, revenue trend and country table",
    "monthly_retention": "customer retention",
    "order_value": "average order value",
    "fct_customer_month": "observed customer revenue",
    "product_revenue": "product ranking",
}

RECOVERY_COMMAND = "python pipeline.py"


class WarehouseNotReportable(Exception):
    """The warehouse is missing, incomplete or not certified for reporting."""


@dataclass(frozen=True)
class Scope:
    scope_type: str            # 'ALL' or 'COUNTRY'
    country_key: str           # '__ALL__' or the sale-line country
    label: str                 # what to show the reader

    @property
    def country(self) -> str | None:
        return None if self.scope_type == "ALL" else self.country_key


GLOBAL_SCOPE = Scope("ALL", "__ALL__", ALL_COUNTRIES)


# --------------------------------------------------------------------------- warehouse status


def open_warehouse(db_path: Path) -> duckdb.DuckDBPyConnection:
    """Open the warehouse read-only. Never creates or builds anything."""
    if not db_path.is_file():
        raise WarehouseNotReportable(f"No warehouse was found at {db_path}.")
    try:
        return duckdb.connect(str(db_path), read_only=True)
    except duckdb.Error as exc:
        raise WarehouseNotReportable(f"The warehouse at {db_path} could not be opened read-only: {exc}") from exc


def build_status(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """The certified run, or raise WarehouseNotReportable with the reason.

    Uses pipeline.reportable_run (latest run succeeded and owns the raw snapshot, the
    same rule as metrics_definitions.sql Q0) and also checks that the raw snapshot still
    carries the run's source fingerprint.
    """
    try:
        run = pipeline.reportable_run(con)
        latest = con.execute(
            f"SELECT run_id, build_state, error_message FROM {pipeline.RUNS_TABLE} "
            "ORDER BY started_at_utc DESC LIMIT 1"
        ).fetchone()
    except duckdb.Error as exc:
        raise WarehouseNotReportable("The warehouse has no pipeline run metadata.") from exc
    if run is None:
        if latest is None:
            raise WarehouseNotReportable("The warehouse has no recorded pipeline run.")
        reason = f"The latest pipeline run ({latest[0]}) is in state '{latest[1]}', not 'succeeded'."
        if latest[1] == pipeline.STATE_SUCCEEDED:
            reason = "The latest successful run no longer owns the raw snapshot."
        raise WarehouseNotReportable(reason)

    details = con.execute(
        f"""SELECT source_file_name, source_file_sha256, row_count, completed_at_utc
            FROM {pipeline.RUNS_TABLE} WHERE run_id = ?""",
        [run["run_id"]],
    ).fetchone()
    raw_shas = con.execute(
        f"SELECT COUNT(DISTINCT source_file_sha256), MIN(source_file_sha256) FROM {pipeline.RAW_TABLE}"
    ).fetchone()
    if raw_shas != (1, details[1]):
        raise WarehouseNotReportable("The raw snapshot does not match the successful run's source fingerprint.")
    return {
        "run_id": run["run_id"],
        "source_file_name": details[0],
        "source_file_sha256": details[1],
        "row_count": details[2],
        "completed_at_utc": details[3],
    }


def model_availability(con: duckdb.DuckDBPyConnection, run_id: str) -> dict[str, str]:
    """Status of each required mart: 'ok', 'missing' or 'stale' (built from another run)."""
    present = {
        row[0]
        for row in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ?", [SCHEMA]
        ).fetchall()
    }
    status = {}
    for model in REQUIRED_MODELS:  # names come from the constant above, never from input
        if model not in present:
            status[model] = "missing"
            continue
        runs = con.execute(f"SELECT COUNT(DISTINCT source_run_id), MIN(source_run_id) FROM {SCHEMA}.{model}").fetchone()
        status[model] = "ok" if runs == (1, run_id) else "stale"
    return status


# --------------------------------------------------------------------------- filter domains


def reporting_months(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Observed calendar months with the source's coverage of each, from monthly_revenue
    (global rows). Date columns are returned as datetime.date."""
    df = con.execute(
        f"""SELECT revenue_month, month_end_date, is_partial_month, coverage_start_date, coverage_end_date
            FROM {SCHEMA}.monthly_revenue WHERE scope_type = 'ALL' ORDER BY revenue_month"""
    ).df()
    for column in ("revenue_month", "month_end_date", "coverage_start_date", "coverage_end_date"):
        df[column] = df[column].dt.date
    return df


def countries(con: duckdb.DuckDBPyConnection) -> list[str]:
    rows = con.execute(
        f"SELECT DISTINCT country_key FROM {SCHEMA}.monthly_revenue WHERE scope_type = 'COUNTRY' ORDER BY 1"
    ).fetchall()
    return [r[0] for r in rows]


def resolve_scope(con: duckdb.DuckDBPyConnection, country: str | None) -> Scope:
    """Map the country control to a mart scope. Unknown countries are rejected."""
    if country in (None, ALL_COUNTRIES):
        return GLOBAL_SCOPE
    if country not in countries(con):
        raise ValueError(f"Unknown country: {country!r}")
    return Scope("COUNTRY", country, country)


# --------------------------------------------------------------------------- KPI 1: revenue (Q1, Q2)


def revenue_summary(con, start: date, end: date, scope: Scope) -> dict[str, Any]:
    row = con.execute(
        f"""SELECT COALESCE(SUM(gross_merchandise_sales), 0),
                   COALESCE(SUM(return_amount_abs), 0),
                   COALESCE(SUM(net_merchandise_revenue), 0),
                   COALESCE(SUM(identified_customer_net_revenue), 0),
                   COALESCE(SUM(anonymous_net_revenue), 0),
                   CAST(COALESCE(SUM(sale_line_count), 0) AS BIGINT),
                   CAST(COALESCE(SUM(return_line_count), 0) AS BIGINT),
                   COUNT(*)
            FROM {SCHEMA}.monthly_revenue
            WHERE scope_type = ? AND country_key = ? AND revenue_month BETWEEN ? AND ?""",
        [scope.scope_type, scope.country_key, start, end],
    ).fetchone()
    keys = ("gross", "returns", "net", "identified_net", "anonymous_net", "sale_lines", "return_lines", "months")
    return dict(zip(keys, row))


def revenue_trend(con, start: date, end: date, scope: Scope) -> pd.DataFrame:
    return con.execute(
        f"""SELECT revenue_month,
                   CAST(net_merchandise_revenue AS DOUBLE) AS net_revenue,
                   CAST(gross_merchandise_sales AS DOUBLE) AS gross_sales,
                   CAST(return_amount_abs AS DOUBLE)       AS returns,
                   is_partial_month
            FROM {SCHEMA}.monthly_revenue
            WHERE scope_type = ? AND country_key = ? AND revenue_month BETWEEN ? AND ?
            ORDER BY revenue_month""",
        [scope.scope_type, scope.country_key, start, end],
    ).df()


def country_revenue(con, start: date, end: date) -> pd.DataFrame:
    """Net revenue by sale-line country for the selected months (countries with activity).

    share_of_total is each country's share of the all-country net revenue for the same
    months; it is NULL when that total is not positive (a share would be meaningless).
    """
    return con.execute(
        f"""SELECT country_key,
                   CAST(SUM(net_merchandise_revenue) AS DOUBLE) AS net_revenue,
                   CASE WHEN SUM(SUM(net_merchandise_revenue)) OVER () > 0
                        THEN CAST(SUM(net_merchandise_revenue) AS DOUBLE)
                             / CAST(SUM(SUM(net_merchandise_revenue)) OVER () AS DOUBLE)
                   END AS share_of_total
            FROM {SCHEMA}.monthly_revenue
            WHERE scope_type = 'COUNTRY' AND revenue_month BETWEEN ? AND ?
            GROUP BY country_key
            HAVING SUM(sale_line_count) + SUM(return_line_count) > 0
            ORDER BY net_revenue DESC, country_key""",
        [start, end],
    ).df()


# --------------------------------------------------------------------------- KPI 2: retention (Q3, Q4)


def retention_trend(con, start: date, end: date, scope: Scope) -> pd.DataFrame:
    """Monthly retention rows as computed by dbt. The denominator of the first selected
    month still comes from the month before it, because dbt computed it on full history."""
    return con.execute(
        f"""SELECT activity_month, current_month_customers, prior_month_customers, retained_customers,
                   retention_rate, is_first_observed_month, is_partial_month, prior_month_is_partial
            FROM {SCHEMA}.monthly_retention
            WHERE scope_type = ? AND country_key = ? AND activity_month BETWEEN ? AND ?
            ORDER BY activity_month""",
        [scope.scope_type, scope.country_key, start, end],
    ).df()


def retention_headline(con, start: date, end: date, scope: Scope) -> dict[str, Any] | None:
    """Q4 within the selection: the latest selected month whose own and prior month are
    calendar-complete and whose rate is defined. None if there is no such month."""
    row = con.execute(
        f"""SELECT activity_month, retained_customers, prior_month_customers, retention_rate
            FROM {SCHEMA}.monthly_retention
            WHERE scope_type = ? AND country_key = ? AND activity_month BETWEEN ? AND ?
              AND NOT is_partial_month AND NOT prior_month_is_partial AND retention_rate IS NOT NULL
            ORDER BY activity_month DESC LIMIT 1""",
        [scope.scope_type, scope.country_key, start, end],
    ).fetchone()
    if row is None:
        return None
    return dict(zip(("month", "retained", "prior", "rate"), row))


# --------------------------------------------------------------------------- KPI 3: AOV (Q5, Q6)


def order_value_summary(con, start: date, end: date, scope: Scope) -> dict[str, Any]:
    """Weighted AOV for the selection: SUM(order value) / SUM(order count). None if no orders."""
    row = con.execute(
        f"""SELECT CAST(COALESCE(SUM(order_count), 0) AS BIGINT),
                   COALESCE(SUM(order_value_total), 0),
                   SUM(order_value_total) / NULLIF(SUM(order_count), 0),
                   CAST(COALESCE(SUM(identified_order_count), 0) AS BIGINT),
                   CAST(COALESCE(SUM(anonymous_order_count), 0) AS BIGINT)
            FROM {SCHEMA}.order_value
            WHERE scope_type = ? AND country_key = ? AND order_month BETWEEN ? AND ?""",
        [scope.scope_type, scope.country_key, start, end],
    ).fetchone()
    return dict(zip(("orders", "order_value_total", "aov", "identified_orders", "anonymous_orders"), row))


# --------------------------------------------------------------------------- KPI 4: observed customer revenue (Q8)


def customer_revenue_summary(con, start: date, end: date, scope: Scope) -> dict[str, Any]:
    """Q8: filter customer-months, aggregate to ONE ROW PER CUSTOMER, then summarize.

    Global scope adds each customer's activity across countries before averaging, so a
    customer is counted once however many countries or months they appear in.
    """
    country = scope.country
    row = con.execute(
        f"""WITH per_customer AS (
                SELECT customer_id,
                       SUM(net_revenue)        AS net_revenue,
                       BOOL_OR(is_purchase_active) AS purchased
                FROM {SCHEMA}.fct_customer_month
                WHERE activity_month BETWEEN ? AND ?
                  AND (CAST(? AS VARCHAR) IS NULL OR country_key = ?)
                GROUP BY customer_id
            )
            SELECT CAST(COUNT(*) AS BIGINT),
                   COALESCE(SUM(net_revenue), 0),
                   AVG(net_revenue),
                   CAST(COUNT(*) FILTER (WHERE NOT purchased) AS BIGINT),
                   CAST(COUNT(*) FILTER (WHERE net_revenue < 0) AS BIGINT)
            FROM per_customer""",
        [start, end, country, country],
    ).fetchone()
    return dict(zip(("customers", "total_net", "average", "returns_only", "negative"), row))


# --------------------------------------------------------------------------- KPI 5: products (Q9, Q10)


def top_products(con, start: date, end: date, scope: Scope, limit: int = 10) -> pd.DataFrame:
    """Q10: one scope, selected months, aggregate by product, then rank
    (net revenue DESC, stock_code ASC)."""
    return con.execute(
        f"""SELECT stock_code,
                   product_description,
                   SUM(net_revenue)                           AS net_revenue,
                   SUM(gross_sales)                           AS gross_sales,
                   SUM(return_amount_abs)                     AS return_amount_abs,
                   CAST(SUM(quantity_sold) AS BIGINT)         AS quantity_sold
            FROM {SCHEMA}.product_revenue
            WHERE scope_type = ? AND country_key = ? AND revenue_month BETWEEN ? AND ?
            GROUP BY stock_code, product_description
            ORDER BY net_revenue DESC, stock_code
            LIMIT ?""",
        [scope.scope_type, scope.country_key, start, end, limit],
    ).df()
