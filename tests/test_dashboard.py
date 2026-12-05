"""Phase 4 tests: the reporting queries and the Streamlit dashboard on the fixture warehouse.

Expected values are derived by hand from tests/fixtures/retail_fixture.csv (row numbers
in comments). The dashboard is executed with Streamlit's AppTest, in-process and headless.
"""

from __future__ import annotations

import re
import shutil
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import duckdb
import pytest
from streamlit.testing.v1 import AppTest

import pipeline
import report_queries as rq

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = str(REPO_ROOT / "dashboard.py")
FULL = (date(2010, 12, 1), date(2011, 3, 1))
JAN = (date(2011, 1, 1), date(2011, 1, 1))
MAR = (date(2011, 3, 1), date(2011, 3, 1))


@pytest.fixture()
def con(built):
    connection = rq.open_warehouse(built["db"])
    yield connection
    connection.close()


def scope(con, country=None):
    return rq.resolve_scope(con, country)


def ranked(df):
    """(stock_code, net revenue) pairs; DuckDB returns DECIMAL as float64 in DataFrames."""
    return [(c, round(v, 6)) for c, v in zip(df.stock_code, df.net_revenue)]


# --------------------------------------------------------------------------- reporting queries


def test_full_period_global_kpis(con):
    g = scope(con)
    r = rq.revenue_summary(con, *FULL, g)
    assert (r["gross"], r["returns"], r["net"]) == (D("77.403333"), D("7.65"), D("69.753333"))
    o = rq.order_value_summary(con, *FULL, g)
    assert (o["orders"], o["order_value_total"]) == (10, D("77.403333"))
    assert o["aov"] == pytest.approx(7.7403333)          # weighted, not the ~7.23 mean of monthly AOVs
    c = rq.customer_revenue_summary(con, *FULL, g)
    assert (c["customers"], c["total_net"], c["returns_only"]) == (4, D("64.653333"), 1)
    assert c["average"] == pytest.approx(16.16333325)
    # Mar 2011 is partial, so the headline is Feb 2011: 1 of 2 January customers.
    h = rq.retention_headline(con, *FULL, g)
    assert (h["month"], h["retained"], h["prior"], h["rate"]) == (date(2011, 2, 1), 1, 2, 0.5)
    top = rq.top_products(con, *FULL, g)
    assert ranked(top) == [("10001", 33.15), ("10003", 21.02), ("10002A", 11.25),
                           ("DCGSSGIRL", 3.333333), ("10007", 1.00)]


def test_customer_revenue_deduplicates_customers_across_countries(con):
    # Jan 2011: 90001 UK 12.75 (row 12); 90002 France 2.50 (row 13) and UK 3.75 (row 14).
    glob = rq.customer_revenue_summary(con, *JAN, scope(con))
    assert (glob["customers"], glob["total_net"]) == (2, D("19.00"))
    assert glob["average"] == pytest.approx(9.50)        # not 19.00 / 3 customer-country rows
    uk = rq.customer_revenue_summary(con, *JAN, scope(con, "United Kingdom"))
    assert (uk["customers"], uk["average"]) == (2, pytest.approx(8.25))


def test_product_ranking_is_aggregated_within_the_selected_scope(con):
    glob = rq.top_products(con, *JAN, scope(con))
    assert ranked(glob) == [("10001", 12.75), ("10002A", 6.25)]
    uk = rq.top_products(con, *JAN, scope(con, "United Kingdom"))
    assert ranked(uk) == [("10001", 12.75), ("10002A", 3.75)]


def test_returns_only_selection_has_undefined_ratios_not_zero(con):
    # Mar 2011, Germany: only the return C900019 (-5.10) by customer 90004.
    de = scope(con, "Germany")
    assert rq.revenue_summary(con, *MAR, de)["net"] == D("-5.10")
    o = rq.order_value_summary(con, *MAR, de)
    assert (o["orders"], o["aov"]) == (0, None)
    c = rq.customer_revenue_summary(con, *MAR, de)
    assert (c["customers"], c["average"], c["returns_only"]) == (1, pytest.approx(-5.10), 1)
    assert rq.retention_headline(con, *MAR, de) is None
    assert rq.retention_trend(con, *MAR, de).retention_rate.isna().all()


def test_retention_keeps_denominator_from_month_before_the_selection(con):
    trend = rq.retention_trend(con, date(2011, 1, 1), date(2011, 3, 1), scope(con))
    first = trend.iloc[0]
    assert (int(first.prior_month_customers), int(first.retained_customers)) == (3, 2)
    assert rq.retention_headline(con, date(2010, 12, 1), date(2010, 12, 1), scope(con)) is None  # first month


def test_country_table_matches_global_scope_and_hides_inactive_countries(con):
    full = rq.country_revenue(con, *FULL)
    assert list(zip(full.country_key, full.net_revenue.round(6))) == [
        ("United Kingdom", 72.333333), ("France", 2.52), ("Germany", -5.10)]
    assert full.share_of_total.iloc[0] == pytest.approx(72.333333 / 69.753333)
    dec = rq.country_revenue(con, date(2010, 12, 1), date(2010, 12, 1))
    assert list(dec.country_key) == ["United Kingdom", "France"]       # no German activity in Dec


def test_unknown_country_is_rejected(con):
    with pytest.raises(ValueError):
        rq.resolve_scope(con, "Atlantis'; DROP TABLE analytics.monthly_revenue; --")


def test_queries_agree_with_metrics_definitions_at_defaults(con):
    text = (REPO_ROOT / "metrics_definitions.sql").read_text(encoding="utf-8")
    statements = dict(zip(re.findall(r"^-- \[(Q\d+)\]", text, flags=re.MULTILINE),
                          (s.query for s in duckdb.extract_statements(text))))
    q8 = con.execute(statements["Q8"]).fetchone()
    c = rq.customer_revenue_summary(con, date(2010, 12, 1), date(2011, 12, 1), scope(con))
    assert (c["customers"], c["total_net"]) == q8[:2] and c["average"] == pytest.approx(q8[2])
    q10 = con.execute(statements["Q10"]).fetchall()
    top = rq.top_products(con, date(2010, 12, 1), date(2011, 12, 1), scope(con))
    assert [(c, d, round(v, 6)) for c, d, v in zip(top.stock_code, top.product_description, top.net_revenue)]         == [(c, d, float(v)) for c, d, v in q10]


# --------------------------------------------------------------------------- dashboard (AppTest)


def render(monkeypatch, db: Path, period=None, country=None) -> AppTest:
    monkeypatch.setenv(pipeline.DB_ENV_VAR, str(db))
    at = AppTest.from_file(DASHBOARD, default_timeout=120)
    at.run()
    if period or country:
        if period:
            at.select_slider(key="period").set_range(*period)
        if country:
            at.selectbox(key="country").select(country)
        at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def metrics(at: AppTest) -> dict[str, str]:
    return {m.label: m.value for m in at.metric}


def copy_of(built, tmp_path: Path) -> Path:
    target = tmp_path / "copy.duckdb"
    shutil.copyfile(built["db"], target)
    return target


def test_dashboard_default_view(monkeypatch, built):
    at = render(monkeypatch, built["db"])
    assert at.title[0].value == "Online Retail Performance"
    assert metrics(at) == {
        "Net merchandise revenue": "£69.75",
        "Customer retention": "50.00%",
        "Average order value": "£7.74",
        "Avg observed revenue per customer": "£16.16",
        "Top product by net revenue": "£33.15",
    }
    captions = " ".join(c.value for c in at.caption)
    assert "1 of 2 Jan 2011 customers" in captions and "10 purchase orders" in captions
    assert "4 identified customers" in captions and "StockCode 10001" in captions
    assert any("Mar 2011 is a partial month" in w.value for w in at.warning)
    assert not at.error
    assert len(at.get("plotly_chart")) == 3


def test_dashboard_empty_and_undefined_selection(monkeypatch, built):
    at = render(monkeypatch, built["db"], period=MAR, country="France")  # France has no March activity
    assert metrics(at) == {
        "Net merchandise revenue": "£0.00",
        "Customer retention": "N/A",
        "Average order value": "N/A",
        "Avg observed revenue per customer": "N/A",
        "Top product by net revenue": "N/A",
    }
    assert any("No eligible product activity" in i.value for i in at.info)
    assert any("undefined for every selected month" in i.value for i in at.info)
    # The comparative country table must not claim France is highlighted when it has no March rows.
    captions = " ".join(c.value for c in at.caption)
    assert "**France** has no eligible activity in these months, so it is not listed." in captions


def test_dashboard_country_table_is_labelled_comparative_context(monkeypatch, built):
    # KPIs cover the UK only (full-period net 72.333333); the table lists all countries
    # (all-country total 69.753333) and must not claim the two totals are equal.
    at = render(monkeypatch, built["db"], country="United Kingdom")
    assert metrics(at)["Net merchandise revenue"] == "£72.33"
    captions = " ".join(c.value for c in at.caption)
    assert "The KPI cards above cover **United Kingdom only**." in captions
    assert "all-country total £69.75" in captions and "**United Kingdom** is highlighted." in captions
    assert "equal to the selected net revenue" not in captions
    assert list(at.table[0].value["Country"]) == ["United Kingdom", "France", "Germany"]


def test_dashboard_dark_theme_preserves_filters_and_values(monkeypatch, built):
    at = render(monkeypatch, built["db"], period=JAN, country="United Kingdom")
    before = metrics(at)
    at.radio(key="theme").set_value("Dark").run()
    assert not at.exception
    assert at.select_slider(key="period").value == JAN
    assert at.selectbox(key="country").value == "United Kingdom"
    assert metrics(at) == before
    assert any("#1F2329" in m.value for m in at.markdown)          # dark CSS applied
    assert len(at.get("plotly_chart")) == 3


def test_dashboard_reset_restores_defaults_but_keeps_theme(monkeypatch, built):
    at = render(monkeypatch, built["db"], period=JAN, country="France")
    at.radio(key="theme").set_value("Dark").run()
    at.button(key="reset").click().run()
    assert at.select_slider(key="period").value == FULL
    assert at.selectbox(key="country").value == rq.ALL_COUNTRIES
    assert at.radio(key="theme").value == "Dark"
    assert metrics(at)["Net merchandise revenue"] == "£69.75"


def test_revenue_measure_changes_chart_not_kpi(monkeypatch, built):
    import base64
    import json

    import numpy as np

    def bars(at):
        y = json.loads(at.get("plotly_chart")[0].proto.spec)["data"][0]["y"]
        if isinstance(y, dict):                                       # plotly base64 typed array
            y = np.frombuffer(base64.b64decode(y["bdata"]), dtype=y["dtype"]).tolist()
        return [round(v, 6) for v in y]

    connection = rq.open_warehouse(built["db"])
    try:
        trend = rq.revenue_trend(connection, *FULL, rq.resolve_scope(connection, None))
    finally:
        connection.close()
    expected = {name: [round(float(v), 6) for v in trend[col]]
                for name, col in [("Net revenue", "net_revenue"), ("Gross sales", "gross_sales"),
                                  ("Returns", "returns")]}
    assert round(sum(expected["Net revenue"]), 6) == 69.753333
    at = render(monkeypatch, built["db"])
    assert bars(at) == expected["Net revenue"]                       # default view is net revenue
    for name in ("Gross sales", "Returns"):
        at.radio(key="revenue_measure").set_value(name).run()
        assert bars(at) == expected[name]
        assert metrics(at)["Net merchandise revenue"] == "£69.75"   # the KPI is never redefined


def test_csv_exports_are_scoped_exact_and_labelled(con):
    import io

    import pandas as pd

    import dashboard_style as ds
    uk = scope(con, "United Kingdom")
    rev = pd.read_csv(io.BytesIO(ds.revenue_csv(rq.revenue_trend(con, *FULL, uk), uk.label)))
    assert list(rev.columns) == ["month", "scope", "gross_merchandise_sales_gbp", "eligible_returns_gbp",
                                 "net_merchandise_revenue_gbp", "is_partial_month"]
    assert set(rev.scope) == {"United Kingdom"} and round(rev.net_merchandise_revenue_gbp.sum(), 6) == 72.333333
    top = rq.top_products(con, *FULL, uk)
    prod = pd.read_csv(io.BytesIO(ds.products_csv(top, uk.label, "Dec 2010 – Mar 2011")), dtype={"stock_code": str})
    assert list(prod["rank"]) == list(range(1, len(top) + 1))
    assert list(prod.stock_code) == list(top.stock_code)


def test_dashboard_refuses_missing_warehouse(monkeypatch, tmp_path):
    at = render(monkeypatch, tmp_path / "absent.duckdb")
    assert "Dashboard unavailable" in at.error[0].value
    assert not at.metric and not at.get("plotly_chart")
    assert not (tmp_path / "absent.duckdb").exists()        # nothing was created


def test_dashboard_refuses_unreportable_run(monkeypatch, built, tmp_path):
    db = copy_of(built, tmp_path)
    pipeline.ingest_source(REPO_ROOT / "tests" / "fixtures" / "retail_fixture.csv", db)  # raw_loaded, not built
    at = render(monkeypatch, db)
    assert "Dashboard unavailable" in at.error[0].value and "raw_loaded" in at.error[0].value
    assert not at.metric


def test_dashboard_marks_missing_and_stale_models_unavailable(monkeypatch, built, tmp_path):
    db = copy_of(built, tmp_path)
    connection = duckdb.connect(str(db))
    try:
        connection.execute("DROP TABLE analytics.order_value")
        connection.execute("UPDATE analytics.product_revenue SET source_run_id = 'another-run'")
    finally:
        connection.close()
    at = render(monkeypatch, db)
    shown = metrics(at)
    assert shown["Average order value"] == "Not available"
    assert shown["Top product by net revenue"] == "Not available"
    assert shown["Net merchandise revenue"] == "£69.75"     # verified sections still render
    assert "order_value" in at.error[0].value and "product_revenue" in at.error[0].value


def test_dashboard_refuses_when_core_model_is_missing(monkeypatch, built, tmp_path):
    db = copy_of(built, tmp_path)
    connection = duckdb.connect(str(db))
    try:
        connection.execute("DROP TABLE analytics.monthly_revenue CASCADE")
    finally:
        connection.close()
    at = render(monkeypatch, db)
    assert "monthly_revenue" in at.error[0].value and not at.metric
