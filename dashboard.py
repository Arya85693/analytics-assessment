"""Online Retail Performance: single-page stakeholder dashboard.

Run with:  python -m streamlit run dashboard.py

Reads only the verified dbt marts through report_queries.py, using a read-only DuckDB
connection, and only when the latest pipeline run is reportable. It never builds or
modifies the warehouse. Python here formats and charts results; it does not define
metrics.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import dashboard_style as ds
import pipeline
import report_queries as rq

T: dict[str, str] = ds.THEMES["Light"]          # set per run from the theme control
PLOT_CONFIG = {"displayModeBar": False, "responsive": True}
DOCS = "https://github.com/Arya85693/analytics-assessment/blob/main"
MEASURES = {"Net revenue": ("net_revenue", "Monthly net merchandise revenue (£)"),
            "Gross sales": ("gross_sales", "Monthly gross merchandise sales (£)"),
            "Returns": ("returns", "Monthly eligible return magnitude (£)")}


# --------------------------------------------------------------------------- formatting


def gbp(value) -> str:
    if value is None or pd.isna(value):
        return "N/A"
    value = Decimal(str(value)).quantize(Decimal("0.01"))
    return f"-£{abs(value):,.2f}" if value < 0 else f"£{value:,.2f}"


def count(value) -> str:
    return f"{int(value):,}"


def pct(value, digits: int = 2) -> str:
    return "N/A" if value is None or pd.isna(value) else f"{value:.{digits}%}"


def share(value) -> str:
    """Share of revenue with one decimal; tiny positive shares are not shown as 0.0%."""
    if value is None or pd.isna(value):
        return "n/a"
    return "<0.1%" if 0 < value < 0.0005 else f"{value:.1%}"


def month_label(value: date) -> str:
    return value.strftime("%b %Y")


def day_label(value: date) -> str:
    return f"{value.day} {value.strftime('%b %Y')}"


def axis_label(value: date, partial: bool) -> str:
    return f"{month_label(value)} (partial)" if partial else month_label(value)


def previous_month(value: date) -> date:
    return date(value.year - 1, 12, 1) if value.month == 1 else date(value.year, value.month - 1, 1)


def base_layout(fig: go.Figure, title: str, height: int) -> go.Figure:
    fig.update_layout(
        title={"text": title, "font": {"size": 14, "color": T["ink"]}, "x": 0, "xanchor": "left"},
        height=height,
        margin={"l": 8, "r": 8, "t": 44, "b": 8},
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
        font={"color": T["muted"], "size": 12, "family": ds.FONT},
        hoverlabel={"bgcolor": T["card"], "bordercolor": T["border"], "font": {"color": T["ink"]}},
        showlegend=False,
        bargap=0.28,
    )
    fig.update_xaxes(showgrid=False, linecolor=T["border"], tickfont={"color": T["muted"]})
    fig.update_yaxes(gridcolor=T["grid"], zerolinecolor=T["border"], tickfont={"color": T["muted"]})
    return fig


# --------------------------------------------------------------------------- page sections


def stop_with_recovery(message: str) -> None:
    st.error(f"**Dashboard unavailable.** {message}")
    st.markdown("No figures are shown, because they could not be certified for the current source snapshot. "
                "Rebuild and verify the warehouse from the repository root, then reload this page:")
    st.code(rq.RECOVERY_COMMAND, language="bash")
    st.caption("The dashboard never rebuilds the warehouse itself.")
    st.stop()


def header(status: dict, months: pd.DataFrame) -> None:
    coverage = f"{day_label(months.coverage_start_date.min())} – {day_label(months.coverage_end_date.max())}"
    built = status["completed_at_utc"].strftime("%d %b %Y %H:%M UTC")
    st.title("Online Retail Performance")
    st.markdown("Merchandise revenue, customer retention and product performance for a UK online retailer.")
    st.markdown(
        '<div class="orp-meta">'
        '<span class="orp-pill"><b>Historical snapshot</b> · not live data</span>'
        f'<span class="orp-pill">Coverage <b>{coverage}</b></span>'
        '<span class="orp-pill">Currency <b>GBP (£)</b></span>'
        f'<span class="orp-pill">Last successful build <b>{built}</b></span>'
        '</div>', unsafe_allow_html=True)
    st.caption(
        f"Source file {status['source_file_name']} · {count(status['row_count'])} rows · "
        f"SHA-256 {status['source_file_sha256'][:12]}… · run {status['run_id']}"
    )


def reset_filters() -> None:
    """Restore the default period and country; the theme is left as chosen."""
    for key in ("period", "country", "revenue_measure"):
        st.session_state.pop(key, None)


def filters(months: pd.DataFrame, country_options: list[str]) -> tuple[date, date, str]:
    options = list(months.revenue_month)
    partial = dict(zip(months.revenue_month, months.is_partial_month))
    left, right, reset = st.columns([3, 1.2, 0.6], vertical_alignment="bottom")
    with reset:
        st.button("Reset filters", key="reset", on_click=reset_filters, width="stretch",
                  help="Full observed period and all countries. Keeps the chosen theme.")
    with left:
        start, end = st.select_slider(
            "Reporting period (inclusive calendar months)",
            options=options,
            value=(options[0], options[-1]),
            format_func=lambda m: axis_label(m, partial[m]),
            key="period",
        )
    with right:
        country = st.selectbox("Country", [rq.ALL_COUNTRIES, *country_options], index=0, key="country",
                               help="Countries are the sale-line Country recorded in the source.")
    return start, end, country


def partial_month_warning(months: pd.DataFrame, start: date, end: date) -> None:
    selected = months[(months.revenue_month >= start) & (months.revenue_month <= end) & months.is_partial_month]
    for row in selected.itertuples():
        st.warning(
            f"**{month_label(row.revenue_month)} is a partial month.** The source covers only "
            f"{day_label(row.coverage_start_date)} to {day_label(row.coverage_end_date)}, so its totals and "
            "rates are not comparable with complete months.",
            icon="⚠️",
        )


def kpi_cards(con, start, end, scope, available) -> dict:
    results: dict = {}
    cards = st.columns(5)

    def unavailable(column, label, model):
        with column, st.container(border=True, height="stretch", key=f"card-na-{model}"):
            st.metric(label, "Not available")
            st.caption(f"Model `{model}` is missing or not from the current build. Run `{rq.RECOVERY_COMMAND}`.")

    if available("monthly_revenue"):
        r = rq.revenue_summary(con, start, end, scope)
        results["revenue"] = r
        with cards[0], st.container(border=True, height="stretch", key="card-kpi-revenue"):
            st.metric("Net merchandise revenue", gbp(r["net"]),
                      help="Paid merchandise sales minus merchandise returns recorded in the selected months. "
                           "Excludes postage, fees, discounts, manual adjustments and other non-product codes.")
            share = (f" ({pct(r['anonymous_net'] / r['net'], 1)})" if r["net"] > 0 else "")
            st.caption(f"Gross sales {gbp(r['gross'])} − returns {gbp(r['returns'])}. "
                       f"Includes anonymous transactions: {gbp(r['anonymous_net'])}{share}.")
            if r["sale_lines"] + r["return_lines"] == 0:
                st.caption("No eligible merchandise activity in this selection.")
    else:
        unavailable(cards[0], "Net merchandise revenue", "monthly_revenue")

    if available("monthly_retention"):
        h = rq.retention_headline(con, start, end, scope)
        results["retention"] = h
        with cards[1], st.container(border=True, height="stretch", key="card-kpi-retention"):
            st.metric("Customer retention", pct(h["rate"]) if h else "N/A",
                      help="Share of identified customers who purchased in the previous calendar month and "
                           "purchased again in this month. Shown for the latest selected month for which both "
                           "months are calendar-complete and the rate is defined.")
            if h:
                st.caption(f"**{month_label(h['month'])}**: {count(h['retained'])} of {count(h['prior'])} "
                           f"{month_label(previous_month(h['month']))} customers purchased again.")
            else:
                st.caption("No selected month has a defined rate with both it and its previous month "
                           "calendar-complete (the first observed month and partial months do not qualify).")
    else:
        unavailable(cards[1], "Customer retention", "monthly_retention")

    if available("order_value"):
        o = rq.order_value_summary(con, start, end, scope)
        results["orders"] = o
        with cards[2], st.container(border=True, height="stretch", key="card-kpi-aov"):
            st.metric("Average order value", gbp(o["aov"]),
                      help="Total value of qualifying purchase orders divided by the number of orders, "
                           "before any later returns. Return invoices are not orders.")
            if o["orders"]:
                st.caption(f"{count(o['orders'])} purchase orders totalling {gbp(o['order_value_total'])}, "
                           "valued before subsequent returns.")
            else:
                st.caption("No qualifying purchase orders in this selection.")
    else:
        unavailable(cards[2], "Average order value", "order_value")

    if available("fct_customer_month"):
        c = rq.customer_revenue_summary(con, start, end, scope)
        results["customers"] = c
        with cards[3], st.container(border=True, height="stretch", key="card-kpi-customers"):
            st.metric("Avg observed revenue per customer", gbp(c["average"]),
                      help="Each identified customer's net merchandise revenue (sales minus returns) in the "
                           "selection, averaged over customers. Historical, not a predictive lifetime value.")
            if c["customers"]:
                st.caption(f"{count(c['customers'])} identified customers, each counted once "
                           f"({count(c['returns_only'])} with returns only). Historical, not predictive CLV.")
            else:
                st.caption("No identified customer activity in this selection.")
    else:
        unavailable(cards[3], "Avg observed revenue per customer", "fct_customer_month")

    if available("product_revenue"):
        top = rq.top_products(con, start, end, scope, limit=10)
        results["products"] = top
        with cards[4], st.container(border=True, height="stretch", key="card-kpi-product"):
            if top.empty:
                st.metric("Top product by net revenue", "N/A")
                st.caption("No product activity in this selection.")
            else:
                best = top.iloc[0]
                st.metric("Top product by net revenue", gbp(best.net_revenue),
                          help="Products ranked by net revenue (sales minus returns) over the whole selection; "
                               "ties are broken by StockCode.")
                st.caption(f"**{best.product_description}** · StockCode {best.stock_code}")
    else:
        unavailable(cards[4], "Top product by net revenue", "product_revenue")
    return results


def month_ticks(months, partial) -> list[str]:
    """Horizontal two-line ticks: the year is shown on the first month and on each January."""
    out = []
    for i, (m, p) in enumerate(zip(months, partial)):
        text = m.strftime("%b<br>%Y") if i == 0 or m.month == 1 else m.strftime("%b")
        out.append(text.replace("<br>", "*<br>", 1) if p and "<br>" in text else text + ("*" if p else ""))
    return out


def revenue_chart(con, start, end, scope, period: str) -> None:
    df = rq.revenue_trend(con, start, end, scope)
    measure = st.radio("Revenue chart measure", list(MEASURES), horizontal=True, key="revenue_measure",
                       label_visibility="collapsed",
                       help="Changes the chart only. The KPI card always shows net revenue.")
    column, title = MEASURES[measure or "Net revenue"]
    labels = month_ticks(df.revenue_month, df.is_partial_month)
    fig = go.Figure(go.Bar(
        x=labels,
        y=df[column].astype("float64"),
        marker={"color": [T["partial"] if p else T["accent"] for p in df.is_partial_month],
                "pattern": {"shape": ["/" if p else "" for p in df.is_partial_month], "fgcolor": T["accent"]},
                "cornerradius": 3},
        customdata=list(zip(df.net_revenue.astype("float64"), df.gross_sales.astype("float64"),
                            df.returns.astype("float64"),
                            [axis_label(m.date(), p) for m, p in zip(df.revenue_month, df.is_partial_month)])),
        hovertemplate="<b>%{customdata[3]}</b><br>Net revenue £%{customdata[0]:,.2f}"
                      "<br>Gross sales £%{customdata[1]:,.2f}<br>Returns £%{customdata[2]:,.2f}<extra></extra>",
    ))
    base_layout(fig, title, 340)
    fig.update_yaxes(tickprefix="£", tickformat="~s")
    st.plotly_chart(fig, config=PLOT_CONFIG,
                    alt=f"Bar chart of {title.lower()} for {scope.label}; partial months hatched.")
    note = r"\* Partial month (hatched). " if df.is_partial_month.any() else ""
    st.caption(f"{note}Hover for exact net, gross and returns values.")
    st.download_button("Download monthly revenue (CSV)", ds.revenue_csv(df, scope.label),
                       file_name="monthly_revenue.csv", mime="text/csv", key="dl_revenue",
                       help=f"Exact GBP values for {scope.label}, {period}.")


def retention_chart(con, start, end, scope) -> None:
    df = rq.retention_trend(con, start, end, scope)
    if df.retention_rate.isna().all():
        st.markdown("**Monthly customer retention (%)**")
        st.info("Retention is undefined for every selected month: either it is the first observed month or "
                "no identified customers purchased in the previous month. Undefined rates are not shown as 0%.")
        return
    labels = month_ticks(df.activity_month, df.is_partial_month)
    rate = df.retention_rate.astype("float64")
    symbols = ["circle-open" if p else "circle" for p in df.is_partial_month]

    def fmt(v):
        return "n/a" if pd.isna(v) else f"{int(v):,}"

    custom = list(zip([fmt(v) for v in df.retained_customers], [fmt(v) for v in df.prior_month_customers],
                      [f"{int(v):,}" for v in df.current_month_customers],
                      [axis_label(m.date(), p) for m, p in zip(df.activity_month, df.is_partial_month)]))
    fig = go.Figure(go.Scatter(
        x=labels, y=rate, mode="lines+markers", connectgaps=False,
        line={"color": T["accent"], "width": 2.5},
        marker={"size": 8, "symbol": symbols, "color": T["accent"], "line": {"color": T["accent"], "width": 2}},
        fill="tozeroy", fillcolor=T["soft"],
        customdata=custom,
        hovertemplate="<b>%{customdata[3]}</b><br>Retention %{y:.2%}<br>%{customdata[0]} of %{customdata[1]} "
                      "previous-month customers purchased again<br>%{customdata[2]} active customers this month"
                      "<extra></extra>",
    ))
    base_layout(fig, "Monthly customer retention (%)", 340)
    fig.update_yaxes(tickformat=".0%", rangemode="tozero")
    st.plotly_chart(fig, config=PLOT_CONFIG,
                    alt=f"Line chart of monthly customer retention for {scope.label}; partial months as open markers.")
    notes = []
    undefined = [month_label(m.date()) for m, r in zip(df.activity_month, df.retention_rate) if pd.isna(r)]
    if undefined:
        notes.append(f"Undefined (not zero), so not plotted: {', '.join(undefined)}.")
    if df.is_partial_month.any():
        notes.append(r"\* Partial month (open marker).")
    if not df.is_first_observed_month.iloc[0]:
        first = df.activity_month.iloc[0].date()
        notes.append(f"{month_label(first)} is compared with {month_label(previous_month(first))} customers, "
                     "even when that month is outside the selected period.")
    if notes:
        st.caption(" ".join(notes))


def product_chart(top: pd.DataFrame, scope, period: str) -> None:
    if top.empty:
        st.info("No eligible product activity for the selected country and period.")
        return
    ordered = top.iloc[::-1]
    ranks = range(len(ordered), 0, -1)
    labels = [f"{r}. {d.title()} · {c}" for r, d, c in zip(ranks, ordered.product_description, ordered.stock_code)]
    net = ordered.net_revenue.astype("float64")
    fig = go.Figure(go.Bar(
        x=net, y=labels, orientation="h", marker={"color": T["accent"], "cornerradius": 3},
        textfont={"color": T["ink"]},
        text=[gbp(v) for v in ordered.net_revenue], textposition="outside", cliponaxis=False,
        customdata=list(zip(ordered.gross_sales.astype("float64"), ordered.return_amount_abs.astype("float64"),
                            ordered.quantity_sold)),
        hovertemplate="<b>%{y}</b><br>Net revenue £%{x:,.2f}<br>Gross sales £%{customdata[0]:,.2f}"
                      "<br>Returns £%{customdata[1]:,.2f}<br>Units sold %{customdata[2]:,}<extra></extra>",
    ))
    base_layout(fig, f"Top {len(top)} products by net revenue (£) · {scope.label} · {period}",
                80 + 34 * len(top))
    fig.update_yaxes(tickfont={"color": T["ink"], "size": 12})
    fig.update_xaxes(tickprefix="£", tickformat="~s", gridcolor=T["grid"], showgrid=True,
                     range=[min(0.0, float(net.min()) * 1.2), max(0.0, float(net.max())) * 1.18 or 1])
    fig.update_yaxes(gridcolor="rgba(0,0,0,0)")
    st.plotly_chart(fig, config=PLOT_CONFIG,
                    alt=f"Horizontal bar chart of the top {len(top)} products by net revenue for {scope.label}, {period}.")
    st.caption("Ranked after adding up the whole selection; ties broken by StockCode. "
               "Includes anonymous transactions; returns reduce a product's revenue.")
    st.download_button("Download top products (CSV)", ds.products_csv(top, scope.label, period),
                       file_name="top_products.csv", mime="text/csv", key="dl_products",
                       help=f"Exact GBP values for {scope.label}, {period}.")


def country_table(con, start, end, scope, period: str, selected_net) -> None:
    st.subheader("Geographic performance")
    df = rq.country_revenue(con, start, end)
    if df.empty:
        st.info("No eligible merchandise activity in any country for the selected period.")
        return
    all_country_total = Decimal(str(round(float(df.net_revenue.sum()), 2)))
    if scope.country is None:
        st.caption(f"Net merchandise revenue by sale-line country · {period}.")
    else:
        listed = scope.country in set(df.country_key)
        where = (f"**{scope.label}** is highlighted." if listed else
                 f"**{scope.label}** has no eligible activity in these months, so it is not listed.")
        st.caption(f"The KPI cards above cover **{scope.label} only**. This table is comparative context: "
                   f"all countries for {period} (all-country total {gbp(all_country_total)}), with shares of "
                   f"all-country revenue. {where}")
    table = pd.DataFrame({
        "Country": df.country_key,
        "Net merchandise revenue (£)": df.net_revenue,
        "Share of revenue": df.share_of_total,
    })
    styled = (table.style
              .format({"Net merchandise revenue (£)": gbp, "Share of revenue": share})
              .hide(axis="index")
              .set_properties(subset=["Net merchandise revenue (£)", "Share of revenue"],
                              **{"text-align": "right"}))
    if table["Share of revenue"].notna().any():
        styled = styled.bar(subset=["Share of revenue"], color=T["bar"], vmin=0, vmax=1, height=70, width=100)
    if scope.country is not None:
        styled = styled.apply(
            lambda row: [f"font-weight: 700; color: {T['accent'] if T['ink'] == '#FFFFFF' else T['ink']}; "
                         f"box-shadow: inset 3px 0 0 {T['accent']}" if row["Country"] == scope.country
                         else "" for _ in row], axis=1)
    st.table(styled, hide_index=True,
             alt=f"Table of net merchandise revenue and share by country for {period}.")
    if scope.country is None and selected_net is not None:
        total = all_country_total
        if total == Decimal(str(selected_net)).quantize(Decimal("0.01")):
            st.caption(f"{len(df)} countries with eligible activity; total {gbp(total)}, "
                       "equal to the selected net revenue.")
        else:
            st.warning(f"Country total {gbp(total)} differs from selected net revenue {gbp(selected_net)}.")
    if df.share_of_total.isna().all():
        st.caption("Shares are not shown because total revenue for the period is not positive.")


def notes(status: dict, months: pd.DataFrame) -> None:
    st.subheader("Data and metric notes")
    coverage = f"{day_label(months.coverage_start_date.min())} to {day_label(months.coverage_end_date.max())}"
    partial = [f"{month_label(r.revenue_month)} (data to {day_label(r.coverage_end_date)})"
               if r.coverage_end_date < r.month_end_date else
               f"{month_label(r.revenue_month)} (data from {day_label(r.coverage_start_date)})"
               for r in months[months.is_partial_month].itertuples()]
    partial_text = (f"**Partial months:** {'; '.join(partial)}. They are hatched or open-marked in charts and "
                    "should not be compared directly with complete months." if partial else
                    "**Partial months:** none in this source.")
    with st.container(border=True, key="card-notes"):
        st.markdown(f"""
- **Historical snapshot:** transactions from {coverage}, loaded from `{status['source_file_name']}`. Figures reflect
  the last verified build and do not update automatically; refresh by running `{rq.RECOVERY_COMMAND}`.
- {partial_text}
- **Revenue** is net paid merchandise revenue in GBP: product sales minus product returns, each in the month
  recorded. Postage, fees, discounts, manual adjustments, bad-debt entries, gift vouchers and zero-price rows are
  excluded. It is not accounting revenue.
- **Manual adjustments:** some sales appear to have been reversed with a manual-adjustment code instead of a
  product return. Manual adjustments are excluded, so those sales still count in revenue, customer and product
  figures (in the original workbook, most notably one large June 2011 order of product 22502). Matching can only
  identify *potential* reversals; the full effect is unknown.
- **Anonymous transactions** (no CustomerID) count toward revenue, orders, AOV and products, but not toward
  retention or customer revenue, because they cannot be attributed to a customer.
- **Retention** compares consecutive calendar months and is undefined, not zero, when there is no previous month
  or no previous-month customers. Global retention counts each customer once across countries.
- **Average order value** is purchase-order value before later returns, weighted over all selected orders.
- **Observed customer revenue** is each identified customer's historical net revenue in the selection, including
  customers with only returns; it is not a predictive customer lifetime value.
""")
    with st.expander("Metric definitions and data-quality documentation"):
        st.markdown(f"""
- [Metric definitions, formulas and limitations]({DOCS}/metrics_documentation.md)
- [Data-quality findings and the financial bridge]({DOCS}/docs/data_quality_findings.md)
- [Executable KPI queries]({DOCS}/metrics_definitions.sql)

Every figure comes from dbt marts that passed 105 data tests and 19 reconciliation checks in the build shown above.
""")


# --------------------------------------------------------------------------- main


def theme_control() -> None:
    global T
    _, right = st.columns([6, 1])
    with right:
        choice = st.radio("Theme", list(ds.THEMES), horizontal=True, key="theme", label_visibility="collapsed")
    T = ds.THEMES[choice or "Light"]
    st.markdown(ds.css(T), unsafe_allow_html=True)


def main() -> None:
    st.set_page_config(page_title="Online Retail Performance", page_icon="📊", layout="wide")
    theme_control()
    db_path = pipeline.resolve_db_path()
    try:
        con = rq.open_warehouse(db_path)
    except rq.WarehouseNotReportable as exc:
        stop_with_recovery(str(exc))
        return
    try:
        try:
            status = rq.build_status(con)
        except rq.WarehouseNotReportable as exc:
            stop_with_recovery(str(exc))
            return
        models = rq.model_availability(con, status["run_id"])
        if models["monthly_revenue"] != "ok":
            stop_with_recovery("The core model `monthly_revenue` is missing or was not built from the "
                               "current successful run.")
        months = rq.reporting_months(con)
        header(status, months)
        problems = [f"`{m}` ({s}) — {rq.REQUIRED_MODELS[m]}" for m, s in models.items() if s != "ok"]
        if problems:
            st.error("**Incomplete warehouse.** These sections are unavailable: " + "; ".join(problems)
                     + f". Run `{rq.RECOVERY_COMMAND}` to rebuild.")

        with st.container(border=True, key="card-toolbar"):
            start, end, country = filters(months, rq.countries(con))
            scope = rq.resolve_scope(con, country)
            period = month_label(start) if start == end else f"{month_label(start)} – {month_label(end)}"
            st.markdown(f'<div class="orp-scope">Showing <span class="orp-tag">{period}</span> · '
                        f'<span class="orp-tag">{scope.label}</span> · GBP</div>', unsafe_allow_html=True)
        partial_month_warning(months, start, end)

        available = lambda model: models.get(model) == "ok"  # noqa: E731
        results = kpi_cards(con, start, end, scope, available)

        st.subheader("Trends")
        left, right = st.columns(2)
        with left, st.container(border=True, key="card-revenue-trend", height="stretch"):
            revenue_chart(con, start, end, scope, period)
        with right, st.container(border=True, key="card-retention-trend", height="stretch"):
            if available("monthly_retention"):
                retention_chart(con, start, end, scope)
            else:
                st.info("Retention trend unavailable: `monthly_retention` is missing.")

        if "products" in results:
            st.subheader("Product performance")
            with st.container(border=True, key="card-products"):
                product_chart(results["products"], scope, period)

        left, right = st.columns([3, 2], gap="large")
        with left:
            selected_net = results.get("revenue", {}).get("net")
            country_table(con, start, end, scope, period, selected_net)
        with right:
            notes(status, months)
    finally:
        con.close()


main()
