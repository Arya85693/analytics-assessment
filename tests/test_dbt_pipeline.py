"""Phase 2 tests: the full pipeline (raw snapshot -> real dbt build -> reconciliation)
on the synthetic fixture, and the build-state marker on success and failure.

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
    assert len(json.loads(reconciliation)["checks_passed"]) == 12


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
