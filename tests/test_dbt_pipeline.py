"""Phase 2 and 3 tests: the full pipeline (raw snapshot -> real dbt build -> reconciliation)
on the synthetic fixture, the build-state marker on success and failure, and the business
metric models (orders/AOV, retention, observed customer revenue, products) plus every
query in metrics_definitions.sql.

The fixture is built once per module through the actual CLI and dbt graph into a
temporary database (dbt target/ and logs/ also go to temporary directories). Expected
values below were derived by hand from tests/fixtures/retail_fixture.csv; they are
literals, not values read back from the implementation.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from decimal import Decimal as D
from pathlib import Path

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import pipeline  # noqa: E402

FIXTURE = REPO_ROOT / "tests" / "fixtures" / "retail_fixture.csv"

EXPECTED_CLASS = {
    2: "sale", 3: "sale", 4: "non_merchandise", 5: "sale", 6: "sale", 7: "sale", 8: "sale",
    9: "return", 10: "non_merchandise", 11: "zero_value", 12: "sale", 13: "sale", 14: "sale",
    15: "zero_value", 16: "inventory_adjustment", 17: "non_merchandise", 18: "sale", 19: "sale",
    20: "unclassified", 21: "negative_price_adjustment", 22: "non_merchandise", 23: "return", 24: "sale",
}
EXPECTED_NON_MERCHANDISE = {4: "shipping", 10: "discount", 17: "bad_debt", 22: "gift_voucher"}

# Hand-derived money (GBP): see the fixture rows.
GROSS = D("77.403333")      # 15.30+5.00+5.10+0.01+0.01+7.65+12.75+2.50+3.75+3.333333+21.00+1.00
RETURNS = D("7.650000")     # 2.55 + 5.10
NET = D("69.753333")
EXCLUDED = D("-87.600000")  # POST 18 + D -5 + B -100.50 + voucher 8.50 + inventory -7.65 + neg price -2 + unclassified 1.05
RAW_TOTAL = D("-17.846667")

# (month, scope_type, country_key, gross, returns, net, identified net, anonymous net, partial)
EXPECTED_MONTHLY = [
    ("2010-12-01", "ALL", "__ALL__", "33.07", "2.55", "30.52", "25.42", "5.10", False),
    ("2011-01-01", "ALL", "__ALL__", "19.00", "0", "19.00", "19.00", "0", False),
    ("2011-02-01", "ALL", "__ALL__", "3.333333", "0", "3.333333", "3.333333", "0", False),
    ("2011-03-01", "ALL", "__ALL__", "22.00", "5.10", "16.90", "16.90", "0", True),
    ("2010-12-01", "COUNTRY", "France", "0.02", "0", "0.02", "0.02", "0", False),
    ("2011-01-01", "COUNTRY", "France", "2.50", "0", "2.50", "2.50", "0", False),
    ("2011-02-01", "COUNTRY", "France", "0", "0", "0", "0", "0", False),
    ("2011-03-01", "COUNTRY", "France", "0", "0", "0", "0", "0", True),
    ("2010-12-01", "COUNTRY", "Germany", "0", "0", "0", "0", "0", False),
    ("2011-01-01", "COUNTRY", "Germany", "0", "0", "0", "0", "0", False),
    ("2011-02-01", "COUNTRY", "Germany", "0", "0", "0", "0", "0", False),
    ("2011-03-01", "COUNTRY", "Germany", "0", "5.10", "-5.10", "-5.10", "0", True),
    ("2010-12-01", "COUNTRY", "United Kingdom", "33.05", "2.55", "30.50", "25.40", "5.10", False),
    ("2011-01-01", "COUNTRY", "United Kingdom", "16.50", "0", "16.50", "16.50", "0", False),
    ("2011-02-01", "COUNTRY", "United Kingdom", "3.333333", "0", "3.333333", "3.333333", "0", False),
    ("2011-03-01", "COUNTRY", "United Kingdom", "22.00", "0", "22.00", "22.00", "0", True),
]


@pytest.fixture(scope="module", autouse=True)
def project_warehouse_untouched():
    warehouse = REPO_ROOT / pipeline.DEFAULT_DB

    def state():
        return (warehouse.stat().st_mtime_ns, warehouse.stat().st_size) if warehouse.exists() else None

    before = state()
    yield
    assert state() == before, "tests modified the project warehouse"


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> dict:
    """Run the real CLI full pipeline (no mode flag) on the fixture into a temp database."""
    work = tmp_path_factory.mktemp("built")
    db = work / "fixture.duckdb"
    env = {k: v for k, v in os.environ.items() if k not in (pipeline.DB_ENV_VAR, pipeline.SOURCE_ENV_VAR)}
    env.update(DBT_TARGET_PATH=str(work / "dbt_target"), DBT_LOG_PATH=str(work / "dbt_logs"))
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / "pipeline.py"), "--source", "tests/fixtures/retail_fixture.csv", "--db", str(db)],
        cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    return {"db": db, "result": json.loads(completed.stdout), "stderr": completed.stderr}


def q(db: Path, sql: str, params: list | None = None) -> list[tuple]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return con.execute(sql, params or []).fetchall()
    finally:
        con.close()


def latest_run(db: Path) -> tuple:
    return q(db, "SELECT run_id, build_state, error_message FROM raw.ingestion_runs ORDER BY started_at_utc DESC LIMIT 1")[0]


def reportable(db: Path):
    con = duckdb.connect(str(db), read_only=True)
    try:
        return pipeline.reportable_run(con)
    finally:
        con.close()


@pytest.fixture()
def built_copy(built, tmp_path: Path) -> Path:
    """A private copy of the successfully built database, for failure scenarios."""
    copy = tmp_path / "copy.duckdb"
    shutil.copyfile(built["db"], copy)
    return copy


# --------------------------------------------------------------------------- successful build


def test_full_run_succeeds_and_is_reportable(built):
    result, db = built["result"], built["db"]
    assert result["mode"] == "full"
    assert result["build_state"] == "succeeded"
    assert "Done. PASS=" in built["stderr"] and "ERROR=0" in built["stderr"]
    run_id, state, error = latest_run(db)
    assert (run_id, state, error) == (result["run_id"], "succeeded", None)
    status = reportable(db)
    assert status["run_id"] == run_id
    assert status["source_file_sha256"] == pipeline.file_sha256(FIXTURE)
    (dbt_seconds, reconciliation), = q(db, "SELECT dbt_seconds, reconciliation FROM raw.ingestion_runs WHERE run_id = ?", [run_id])
    assert dbt_seconds > 0
    assert len(json.loads(reconciliation)["checks_passed"]) == 19


def test_unclassified_row_surfaces_as_dbt_warning(built):
    assert "warn_unclassified_rows" in built["stderr"] and "WARN=1" in built["stderr"]


def test_staging_preserves_every_raw_row(built):
    db = built["db"]
    rows = q(db, "SELECT source_row_number, source_run_id FROM analytics.stg_transactions ORDER BY 1")
    assert [r[0] for r in rows] == list(range(2, 25))
    assert {r[1] for r in rows} == {built["result"]["run_id"]}


def test_identifier_and_text_normalization(built):
    rows = {r[0]: r[1:] for r in q(built["db"], """
        SELECT source_row_number, stock_code_raw, stock_code, description, customer_id, is_identified_customer
        FROM analytics.stg_transactions""")}
    assert rows[24][:3] == ("10007 ", "10007", "TEST CUP")      # trimmed; raw preserved
    assert rows[22][:2] == ("gift_0001_10", "GIFT_0001_10")      # upper-cased for matching
    assert rows[15][2] is None                                    # blank description -> NULL
    assert rows[5][3:] == (None, False)                           # anonymous, kept
    assert rows[2][3:] == ("90001", True)


def test_transaction_classification_matches_hand_derived(built):
    actual = dict(q(built["db"], "SELECT source_row_number, transaction_class FROM analytics.stg_transactions"))
    assert actual == EXPECTED_CLASS


def test_non_merchandise_categories_and_reasons(built):
    rows = q(built["db"], """SELECT source_row_number, non_merchandise_category, exclusion_reason
                              FROM analytics.stg_transactions WHERE NOT is_merchandise""")
    assert {r[0]: r[1] for r in rows} == EXPECTED_NON_MERCHANDISE
    assert all(r[2] for r in rows)
    excluded = q(built["db"], """SELECT count(*) FROM analytics.stg_transactions
                                  WHERE NOT is_revenue_eligible AND exclusion_reason IS NULL""")
    assert excluded == [(0,)]


def test_revenue_events_contain_only_sales_and_returns_with_correct_signs(built):
    rows = q(built["db"], "SELECT source_row_number, event_type, revenue_amount, gross_sales_amount, return_amount_abs FROM analytics.int_revenue_events")
    expected_rows = {n for n, c in EXPECTED_CLASS.items() if c in ("sale", "return")}
    assert {r[0] for r in rows} == expected_rows and len(rows) == 14
    for _, event_type, amount, gross, ret in rows:
        if event_type == "sale":
            assert amount > 0 and gross == amount and ret == 0
        else:
            assert amount < 0 and ret == -amount and gross == 0


def test_fractional_penny_precision_is_exact(built):
    db = built["db"]
    amounts = dict(q(db, "SELECT source_row_number, line_amount FROM analytics.stg_transactions WHERE source_row_number IN (6, 7, 18)"))
    assert amounts == {6: D("0.010000"), 7: D("0.010000"), 18: D("3.333333")}
    types = dict(q(db, """SELECT table_name || '.' || column_name, data_type FROM information_schema.columns
                          WHERE table_schema = 'analytics' AND column_name IN
                          ('unit_price', 'line_amount', 'revenue_amount', 'net_merchandise_revenue')"""))
    assert types == {
        "stg_transactions.unit_price": "DECIMAL(18,6)",
        "stg_transactions.line_amount": "DECIMAL(24,6)",
        "int_revenue_events.unit_price": "DECIMAL(18,6)",
        "int_revenue_events.revenue_amount": "DECIMAL(24,6)",
        "monthly_revenue.net_merchandise_revenue": "DECIMAL(24,6)",
    }


def test_financial_bridge_matches_hand_derived_totals(built):
    db = built["db"]
    assert q(db, "SELECT sum(gross_sales_amount), sum(return_amount_abs), sum(revenue_amount) FROM analytics.int_revenue_events") == [(GROSS, RETURNS, NET)]
    eligible, excluded, total, rows = q(db, """
        SELECT sum(signed_line_value) FILTER (WHERE contributes_to_net_revenue),
               sum(signed_line_value) FILTER (WHERE NOT contributes_to_net_revenue),
               sum(signed_line_value), sum(row_count)
        FROM analytics.audit_transactions""")[0]
    assert (eligible, excluded, total, rows) == (NET, EXCLUDED, RAW_TOTAL, 23)
    assert GROSS - RETURNS == NET and NET + EXCLUDED == RAW_TOTAL


def test_monthly_revenue_matches_hand_derived_table(built):
    rows = q(built["db"], """
        SELECT strftime(revenue_month, '%Y-%m-%d'), scope_type, country_key, gross_merchandise_sales,
               return_amount_abs, net_merchandise_revenue, identified_customer_net_revenue,
               anonymous_net_revenue, is_partial_month
        FROM analytics.monthly_revenue ORDER BY scope_type, country_key, revenue_month""")
    expected = [(m, s, c, D(g), D(r), D(n), D(i), D(a), p) for m, s, c, g, r, n, i, a, p in EXPECTED_MONTHLY]
    assert rows == expected


def test_country_scope_reconciles_to_global_scope_each_month(built):
    rows = q(built["db"], "SELECT revenue_month, scope_type, net_merchandise_revenue FROM analytics.monthly_revenue")
    months = {r[0] for r in rows}
    for month in months:
        global_net = sum(r[2] for r in rows if r[0] == month and r[1] == "ALL")
        country_net = sum(r[2] for r in rows if r[0] == month and r[1] == "COUNTRY")
        assert global_net == country_net
    assert sum(r[2] for r in rows if r[1] == "ALL") == NET


# --------------------------------------------------------------------------- build-state markers


def test_dbt_failure_marks_run_failed_and_not_reportable(built_copy: Path, monkeypatch):
    monkeypatch.setattr(pipeline, "DBT_COMMAND", [sys.executable, "-c", "import sys; sys.exit(3)"])
    with pytest.raises(pipeline.BuildError, match="exit code 3"):
        pipeline.run_pipeline(FIXTURE, built_copy)
    _, state, error = latest_run(built_copy)
    assert state == "failed" and "BuildError" in error
    assert reportable(built_copy) is None
    # Marts from the earlier successful build still exist but no longer count.
    assert q(built_copy, "SELECT count(*) FROM analytics.monthly_revenue") == [(16,)]


def test_stale_marts_fail_reconciliation(built_copy: Path, monkeypatch):
    # Skip dbt: the marts on disk belong to the earlier run, so the real provenance
    # checks in verify_build must reject them.
    monkeypatch.setattr(pipeline, "run_dbt_build", lambda db_path: 0.0)
    with pytest.raises(pipeline.ReconciliationError, match="staging built from this run"):
        pipeline.run_pipeline(FIXTURE, built_copy)
    assert latest_run(built_copy)[1] == "failed"
    assert reportable(built_copy) is None


def test_interrupted_build_is_not_reportable(built_copy: Path, monkeypatch):
    def interrupted(db_path):
        raise KeyboardInterrupt

    monkeypatch.setattr(pipeline, "run_dbt_build", interrupted)
    with pytest.raises(KeyboardInterrupt):
        pipeline.run_pipeline(FIXTURE, built_copy)
    assert latest_run(built_copy)[1] == "failed"
    assert reportable(built_copy) is None


def test_ingest_only_after_success_invalidates_reportability(built_copy: Path):
    assert reportable(built_copy) is not None
    pipeline.ingest_source(FIXTURE, built_copy)
    assert latest_run(built_copy)[1] == "raw_loaded"
    assert reportable(built_copy) is None


def test_success_marker_refused_when_run_is_not_latest(built_copy: Path):
    run_id, _, _ = latest_run(built_copy)
    sha = pipeline.file_sha256(FIXTURE)
    con = duckdb.connect(str(built_copy))
    try:
        con.execute("UPDATE raw.ingestion_runs SET build_state = 'building' WHERE run_id = ?", [run_id])
        con.execute("""INSERT INTO raw.ingestion_runs (run_id, pipeline_mode, build_state, loader_version,
                           source_file_name, source_format, source_file_sha256, source_file_bytes, started_at_utc)
                       VALUES ('newer', 'full', 'started', '1.0', 'x.csv', 'csv', ?, 1, now()::timestamp + interval 1 day)""", [sha])
    finally:
        con.close()
    with pytest.raises(pipeline.PipelineError, match="could not be marked succeeded"):
        pipeline._mark_succeeded(built_copy, run_id, sha, 1.0, {})
    assert q(built_copy, "SELECT count(*) FROM raw.ingestion_runs WHERE build_state = 'succeeded'") == [(0,)]


# --------------------------------------------------------------------------- Phase 3 business metrics
# Every expected value below was derived by hand from the fixture rows (CSV row numbers in
# comments), not read back from the models.

# (invoice_no, order_value, customer_id, customer_status, order_country_key, order_month, sale lines)
EXPECTED_ORDERS = [
    ("900001", "20.30", "90001", "identified", "United Kingdom", "2010-12-01", 2),  # rows 2-3, POST row 4 excluded
    ("900002", "5.10", None, "anonymous", "United Kingdom", "2010-12-01", 1),       # row 5, anonymous kept
    ("900003", "0.02", "90002", "identified", "France", "2010-12-01", 2),           # rows 6-7, duplicates kept
    ("900004", "7.65", "90003", "identified", "United Kingdom", "2010-12-01", 1),
    ("900008", "12.75", "90001", "identified", "United Kingdom", "2011-01-01", 1),
    ("900009", "2.50", "90002", "identified", "France", "2011-01-01", 1),
    ("900010", "3.75", "90002", "identified", "United Kingdom", "2011-01-01", 1),
    ("900014", "3.333333", "90001", "identified", "United Kingdom", "2011-02-01", 1),
    ("900015", "21.00", "90003", "identified", "United Kingdom", "2011-03-01", 1),
    ("900020", "1.00", "90001", "identified", "United Kingdom", "2011-03-01", 1),
]

# (month, scope_type, country_key, order_count, order_value_total, AOV or None)
EXPECTED_ORDER_VALUE = [
    ("2010-12-01", "ALL", "__ALL__", 4, "33.07", "8.2675"),
    ("2011-01-01", "ALL", "__ALL__", 3, "19.00", "6.333333"),
    ("2011-02-01", "ALL", "__ALL__", 1, "3.333333", "3.333333"),
    ("2011-03-01", "ALL", "__ALL__", 2, "22.00", "11.00"),
    ("2010-12-01", "COUNTRY", "France", 1, "0.02", "0.02"),
    ("2011-01-01", "COUNTRY", "France", 1, "2.50", "2.50"),
    ("2011-02-01", "COUNTRY", "France", 0, "0", None),
    ("2011-03-01", "COUNTRY", "France", 0, "0", None),
    ("2010-12-01", "COUNTRY", "Germany", 0, "0", None),
    ("2011-01-01", "COUNTRY", "Germany", 0, "0", None),
    ("2011-02-01", "COUNTRY", "Germany", 0, "0", None),
    ("2011-03-01", "COUNTRY", "Germany", 0, "0", None),
    ("2010-12-01", "COUNTRY", "United Kingdom", 3, "33.05", "11.016667"),
    ("2011-01-01", "COUNTRY", "United Kingdom", 2, "16.50", "8.25"),
    ("2011-02-01", "COUNTRY", "United Kingdom", 1, "3.333333", "3.333333"),
    ("2011-03-01", "COUNTRY", "United Kingdom", 2, "22.00", "11.00"),
]

# (customer_id, month, country_key, net_revenue, is_purchase_active)
EXPECTED_CUSTOMER_MONTH = [
    ("90001", "2010-12-01", "United Kingdom", "17.75", True),   # 20.30 sale - 2.55 return
    ("90001", "2011-01-01", "United Kingdom", "12.75", True),
    ("90001", "2011-02-01", "United Kingdom", "3.333333", True),
    ("90001", "2011-03-01", "United Kingdom", "1.00", True),
    ("90002", "2010-12-01", "France", "0.02", True),
    ("90002", "2011-01-01", "France", "2.50", True),
    ("90002", "2011-01-01", "United Kingdom", "3.75", True),
    ("90003", "2010-12-01", "United Kingdom", "7.65", True),
    ("90003", "2011-03-01", "United Kingdom", "21.00", True),
    ("90004", "2011-03-01", "Germany", "-5.10", False),         # returns only
]

# (customer_id, net_revenue, is_returns_only)
EXPECTED_CUSTOMERS = [
    ("90001", "34.833333", False),
    ("90002", "6.27", False),
    ("90003", "28.65", False),
    ("90004", "-5.10", True),
]
IDENTIFIED_NET = D("64.653333")

# (month, scope_type, country_key, current, prior, retained, rate)
EXPECTED_RETENTION = [
    ("2010-12-01", "ALL", "__ALL__", 3, None, None, None),          # first observed month
    ("2011-01-01", "ALL", "__ALL__", 2, 3, 2, 2 / 3),                # 90002 counted once across 2 countries
    ("2011-02-01", "ALL", "__ALL__", 1, 2, 1, 0.5),
    ("2011-03-01", "ALL", "__ALL__", 2, 1, 1, 1.0),                  # 90003 skipped Jan-Feb: not retained
    ("2010-12-01", "COUNTRY", "France", 1, None, None, None),
    ("2011-01-01", "COUNTRY", "France", 1, 1, 1, 1.0),
    ("2011-02-01", "COUNTRY", "France", 0, 1, 0, 0.0),
    ("2011-03-01", "COUNTRY", "France", 0, 0, 0, None),             # zero denominator
    ("2010-12-01", "COUNTRY", "Germany", 0, None, None, None),
    ("2011-01-01", "COUNTRY", "Germany", 0, 0, 0, None),
    ("2011-02-01", "COUNTRY", "Germany", 0, 0, 0, None),
    ("2011-03-01", "COUNTRY", "Germany", 0, 0, 0, None),            # 90004 return is not activity
    ("2010-12-01", "COUNTRY", "United Kingdom", 2, None, None, None),
    ("2011-01-01", "COUNTRY", "United Kingdom", 2, 2, 1, 0.5),      # 90002 UK in Jan is new in UK
    ("2011-02-01", "COUNTRY", "United Kingdom", 1, 2, 1, 0.5),
    ("2011-03-01", "COUNTRY", "United Kingdom", 2, 1, 1, 1.0),
]

EXPECTED_PRODUCTS = {
    "10001": ("TEST MUG RED", "latest_sale"),        # later inventory/return descriptions ignored
    "10002A": ("TEST MUG BLUE", "latest_sale"),
    "10003": ("TEST PEN", "latest_sale"),
    "10004": ("10004", "stock_code_fallback"),
    "10005": ("10005", "stock_code_fallback"),
    "10006": ("10006", "stock_code_fallback"),
    "10007": ("TEST CUP", "latest_sale"),
    "DCGSSGIRL": ("TEST GIRL SET", "latest_sale"),
}

# Full-period global ranking: net DESC, stock_code ASC.
EXPECTED_TOP_PRODUCTS = [
    ("10001", "33.15"),       # 40.80 gross - 7.65 returns
    ("10003", "21.02"),
    ("10002A", "11.25"),
    ("DCGSSGIRL", "3.333333"),
    ("10007", "1.00"),
]


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def test_fct_orders_match_hand_derived_orders(built):
    rows = q(built["db"], """SELECT invoice_no, order_value, customer_id, customer_status, order_country_key,
                                    order_month, sale_line_count FROM analytics.fct_orders ORDER BY invoice_no""")
    expected = [(i, D(v), c, st, k, m, n) for i, v, c, st, k, m, n in EXPECTED_ORDERS]
    assert [(r[0], r[1], r[2], r[3], r[4], _iso(r[5]), r[6]) for r in rows] == expected
    assert sum(r[1] for r in rows) == GROSS


def test_aov_is_weighted_total_over_count_not_mean_of_monthly(built):
    db = built["db"]
    rows = q(db, """SELECT order_month, scope_type, country_key, order_count, order_value_total, average_order_value
                    FROM analytics.order_value ORDER BY scope_type, country_key, order_month""")
    expected = [(m, s, k, n, D(t), None if a is None else D(a).quantize(D("0.000001")))
                for m, s, k, n, t, a in EXPECTED_ORDER_VALUE]
    assert [(_iso(r[0]),) + tuple(r[1:]) for r in rows] == expected
    (count, total, aov), = q(db, """SELECT sum(order_count), sum(order_value_total),
                                          sum(order_value_total) / sum(order_count)
                                   FROM analytics.order_value WHERE scope_type = 'ALL'""")
    assert (count, total) == (10, GROSS)
    assert aov == pytest.approx(7.7403333)
    unweighted = sum(D(a) for _, s, _, _, _, a in EXPECTED_ORDER_VALUE if s == "ALL") / 4
    assert abs(float(aov) - float(unweighted)) > 0.5  # 7.74 vs about 7.23


def test_customer_month_activity(built):
    rows = q(built["db"], """SELECT customer_id, activity_month, country_key, net_revenue, is_purchase_active
                             FROM analytics.fct_customer_month ORDER BY 1, 2, 3""")
    assert [(r[0], _iso(r[1]), r[2], r[3], r[4]) for r in rows] == \
        [(c, m, k, D(v), a) for c, m, k, v, a in EXPECTED_CUSTOMER_MONTH]


def test_observed_customer_revenue(built):
    db = built["db"]
    rows = q(db, "SELECT customer_id, net_revenue, is_returns_only FROM analytics.customer_revenue ORDER BY 1")
    assert rows == [(c, D(v), r) for c, v, r in EXPECTED_CUSTOMERS]
    (n, total, avg), = q(db, "SELECT count(*), sum(net_revenue), avg(net_revenue) FROM analytics.customer_revenue")
    assert (n, total) == (4, IDENTIFIED_NET)
    assert float(avg) == pytest.approx(16.16333325)
    # Anonymous order 900002 (5.10) is excluded: identified net = net - anonymous net.
    assert total == NET - D("5.10")


def test_retention_global_dedup_country_scope_and_undefined_rates(built):
    rows = q(built["db"], """SELECT activity_month, scope_type, country_key, current_month_customers,
                                    prior_month_customers, retained_customers, retention_rate
                             FROM analytics.monthly_retention ORDER BY scope_type, country_key, activity_month""")
    assert len(rows) == len(EXPECTED_RETENTION)
    for got, exp in zip(rows, EXPECTED_RETENTION):
        assert (_iso(got[0]),) + tuple(got[1:6]) == exp[:6], got
        assert (got[6] is None) == (exp[6] is None) and (exp[6] is None or got[6] == pytest.approx(exp[6])), got


def test_retention_prior_month_survives_display_filter(built):
    # A display filter starting in January must still see December's denominator.
    rows = q(built["db"], """SELECT prior_month_customers, retained_customers FROM analytics.monthly_retention
                             WHERE scope_type = 'ALL' AND activity_month >= DATE '2011-01-01'
                             ORDER BY activity_month LIMIT 1""")
    assert rows == [(3, 2)]


def test_dim_products_canonical_descriptions(built):
    rows = q(built["db"], "SELECT stock_code, product_description, description_source FROM analytics.dim_products")
    assert {r[0]: (r[1], r[2]) for r in rows} == EXPECTED_PRODUCTS
    assert len(rows) == len(EXPECTED_PRODUCTS)


def test_product_revenue_ranking_totals_and_no_fan_out(built):
    db = built["db"]
    ranked = q(db, """SELECT stock_code, sum(net_revenue) AS net FROM analytics.product_revenue
                      WHERE scope_type = 'ALL' GROUP BY 1 ORDER BY net DESC, stock_code""")
    assert ranked == [(c, D(v)) for c, v in EXPECTED_TOP_PRODUCTS]
    totals = q(db, "SELECT scope_type, sum(net_revenue) FROM analytics.product_revenue GROUP BY 1 ORDER BY 1")
    assert totals == [("ALL", NET), ("COUNTRY", NET)]
    (rows, keys), = q(db, """SELECT count(*), count(DISTINCT (revenue_month, scope_type, country_key, stock_code))
                             FROM analytics.product_revenue""")
    assert rows == keys


def _metric_queries() -> list[tuple[str, str]]:
    import re
    text = (REPO_ROOT / "metrics_definitions.sql").read_text(encoding="utf-8")
    statements = [s.query for s in duckdb.extract_statements(text)]
    labels = re.findall(r"^-- \[(Q\d+)\]", text, flags=re.MULTILINE)
    assert len(labels) == len(statements) == 11
    return list(zip(labels, statements))


def test_every_metrics_definition_query_executes(built):
    con = duckdb.connect(str(built["db"]), read_only=True)
    try:
        results = {label: con.execute(sql).fetchall() for label, sql in _metric_queries()}
    finally:
        con.close()
    assert results["Q0"][0][1] == "succeeded" and results["Q0"][0][-1] is True
    assert [r[3] for r in results["Q1"]] == [D("30.52"), D("19.00"), D("3.333333"), D("16.90")]
    assert results["Q2"] == [("United Kingdom", D("74.883333"), D("2.55"), D("72.333333")),
                             ("France", D("2.52"), D("0"), D("2.52")),
                             ("Germany", D("0"), D("5.10"), D("-5.10"))]
    assert [(r[1], r[2], r[3]) for r in results["Q3"]] == [(3, None, None), (2, 3, 2), (1, 2, 1), (2, 1, 1)]
    # Headline: March is partial, so the latest complete month is February (1 of 2).
    assert [(_iso(r[0]), r[1], r[2], r[3]) for r in results["Q4"]] == [("2011-02-01", 1, 2, 0.5)]
    assert results["Q5"][0][:2] == (10, GROSS) and float(results["Q5"][0][2]) == pytest.approx(7.7403333)
    assert [r[1] for r in results["Q6"]] == [4, 3, 1, 2]
    assert results["Q7"][0][:2] == (4, IDENTIFIED_NET) and results["Q7"][0][4:] == (1, 1)
    assert results["Q8"][0] == results["Q7"][0][:3]
    assert [(r[0], r[2]) for r in results["Q9"]] == [(c, D(v)) for c, v in EXPECTED_TOP_PRODUCTS]
    assert results["Q10"] == [r[:3] for r in results["Q9"]]
