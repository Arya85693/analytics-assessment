-- =====================================================================================
-- metrics_definitions.sql
-- Canonical, executable definitions of the five business KPIs (DuckDB SQL).
-- =====================================================================================
--
-- Prerequisites
--   1. Build the warehouse:  python pipeline.py
--      (raw snapshot, then dbt build, then cross-layer reconciliation).
--   2. Query only a reportable warehouse. The first query below must return
--      build_state = 'succeeded'. Any other state means the tables are not certified
--      for this source snapshot.
--   3. Connect to data/warehouse.duckdb (or the ANALYTICS_DB_PATH override) read-only.
--
-- Conventions
--   * Money is GBP, exact DECIMAL(24,6). Round only for display.
--   * scope_type = 'ALL' with country_key = '__ALL__' is the global scope.
--     scope_type = 'COUNTRY' uses the sale-line Country ('__UNKNOWN__' if blank).
--     Never add ALL and COUNTRY rows together. Never average per-country rates.
--   * Revenue is net paid merchandise revenue: eligible sales minus eligible returns,
--     returns in the month they were recorded. It is not accounting revenue.
--   * is_partial_month marks months the source does not fully cover
--     (December 2010 starts 2010-12-01, December 2011 ends 2011-12-09).
--
-- Models (dbt, schema analytics)
--   monthly_revenue     models/marts/monthly_revenue.sql
--                       grain: revenue_month x scope_type x country_key (dense grid)
--   monthly_retention   models/marts/monthly_retention.sql
--                       grain: activity_month x scope_type x country_key (dense grid)
--   order_value         models/marts/order_value.sql
--                       grain: order_month x scope_type x country_key (dense grid)
--   fct_orders          models/intermediate/fct_orders.sql
--                       grain: one row per qualifying purchase invoice
--   customer_revenue    models/marts/customer_revenue.sql
--                       grain: one row per identified customer (full observation)
--   fct_customer_month  models/intermediate/fct_customer_month.sql
--                       grain: customer_id x activity_month x country_key
--   product_revenue     models/marts/product_revenue.sql
--                       grain: revenue_month x scope_type x country_key x stock_code (sparse)
--   dim_products        models/intermediate/dim_products.sql
--                       grain: one row per merchandise stock_code
--
-- Each query is labeled [Qn]. Every query is executed by tests/test_dbt_pipeline.py
-- on the fixture warehouse. Comments in this file contain no semicolons, so the file
-- can be split into statements safely.
-- =====================================================================================


-- [Q0] Reportable run status. Run first. The warehouse is reportable only when
-- is_reportable is true: the latest run succeeded and owns the raw snapshot
-- (the same rule as pipeline.reportable_run).
select
    r.run_id,
    r.build_state,
    r.source_file_sha256,
    r.row_count,
    r.completed_at_utc,
    r.build_state = 'succeeded'
        and (select count(distinct run_id) from raw.source_transactions) = 1
        and (select min(run_id) from raw.source_transactions) = r.run_id  as is_reportable
from raw.ingestion_runs as r
order by r.started_at_utc desc
limit 1;


-- [Q1] KPI 1 - Monthly net merchandise revenue, global scope.
-- Grain: one row per calendar month.
select
    revenue_month,
    gross_merchandise_sales,
    return_amount_abs,
    net_merchandise_revenue,
    is_partial_month
from analytics.monthly_revenue
where scope_type = 'ALL'
order by revenue_month;


-- [Q2] KPI 1 - Net merchandise revenue by country over the full observed period.
-- Reuses monthly_revenue (COUNTRY scope). Aggregate months first, then rank.
-- For a date range, add a revenue_month filter before the GROUP BY.
select
    country_key,
    sum(gross_merchandise_sales)  as gross_merchandise_sales,
    sum(return_amount_abs)        as return_amount_abs,
    sum(net_merchandise_revenue)  as net_merchandise_revenue
from analytics.monthly_revenue
where scope_type = 'COUNTRY'
group by country_key
order by net_merchandise_revenue desc, country_key;


-- [Q3] KPI 2 - Monthly customer retention, global scope.
-- retention_rate = retained_customers / prior_month_customers.
-- NULL for the first observed month and for a zero denominator.
select
    activity_month,
    current_month_customers,
    prior_month_customers,
    retained_customers,
    retention_rate,
    is_partial_month,
    prior_month_is_partial
from analytics.monthly_retention
where scope_type = 'ALL'
order by activity_month;


-- [Q4] KPI 2 - Headline retention: the latest month where both the month and its prior
-- month are complete and the rate is defined. On the full source this is 2011-11-01.
select
    activity_month,
    retained_customers,
    prior_month_customers,
    retention_rate
from analytics.monthly_retention
where scope_type = 'ALL'
  and not is_partial_month
  and not prior_month_is_partial
  and retention_rate is not null
order by activity_month desc
limit 1;


-- [Q5] KPI 3 - Average Order Value over the full observed period, global scope.
-- Weighted: total order value / total order count. Never average monthly AOVs.
select
    sum(order_count)                                         as order_count,
    sum(order_value_total)                                   as order_value_total,
    sum(order_value_total) / nullif(sum(order_count), 0)     as average_order_value
from analytics.order_value
where scope_type = 'ALL';


-- [Q6] KPI 3 - Monthly Average Order Value, global scope.
-- For a country, use scope_type = 'COUNTRY' and the country_key.
-- For any multi-month or multi-country selection, use SUM(total) / SUM(count) as in Q5.
select
    order_month,
    order_count,
    order_value_total,
    average_order_value,
    is_partial_month
from analytics.order_value
where scope_type = 'ALL'
order by order_month;


-- [Q7] KPI 4 - Observed customer revenue over the full observed period.
-- One row per identified customer with eligible activity. Returns-only customers are
-- included (net revenue may be negative). Anonymous transactions are excluded.
select
    count(*)                                        as eligible_identified_customers,
    sum(net_revenue)                                as total_net_revenue,
    avg(net_revenue)                                as average_observed_revenue,
    median(net_revenue)                             as median_observed_revenue,
    count(*) filter (where is_returns_only)         as returns_only_customers,
    count(*) filter (where net_revenue < 0)         as negative_net_customers
from analytics.customer_revenue;


-- [Q8] KPI 4 - Canonical filtered observed customer revenue.
-- Filter fct_customer_month first, aggregate to ONE ROW PER CUSTOMER, then summarize.
-- A NULL country_key in params means all countries. With the defaults below
-- (the full observed range, all countries) the result equals Q7.
with params as (
    select date '2010-12-01' as start_month,
           date '2011-12-01' as end_month,
           cast(null as varchar) as country_key
),
per_customer as (
    select cm.customer_id, sum(cm.net_revenue) as net_revenue
    from analytics.fct_customer_month as cm
    cross join params as p
    where cm.activity_month between p.start_month and p.end_month
      and (p.country_key is null or cm.country_key = p.country_key)
    group by cm.customer_id
)
select
    count(*)          as eligible_identified_customers,
    sum(net_revenue)  as total_net_revenue,
    avg(net_revenue)  as average_observed_revenue
from per_customer;


-- [Q9] KPI 5 - Top 10 products by net revenue over the full observed period.
-- Aggregate the selection first, then rank: net revenue DESC, stock_code ASC.
-- Signed (sales minus returns) and includes anonymous transactions.
select
    stock_code,
    product_description,
    sum(net_revenue)        as net_revenue,
    sum(gross_sales)        as gross_sales,
    sum(return_amount_abs)  as return_amount_abs,
    sum(quantity_sold)      as quantity_sold
from analytics.product_revenue
where scope_type = 'ALL'
group by stock_code, product_description
order by net_revenue desc, stock_code
limit 10;


-- [Q10] KPI 5 - Canonical filtered top 10 products (date range and optional country).
-- A NULL country_key in params means the global scope. With the defaults below the
-- result equals Q9.
with params as (
    select date '2010-12-01' as start_month,
           date '2011-12-01' as end_month,
           cast(null as varchar) as country_key
)
select
    pr.stock_code,
    pr.product_description,
    sum(pr.net_revenue) as net_revenue
from analytics.product_revenue as pr
cross join params as p
where pr.revenue_month between p.start_month and p.end_month
  and ((p.country_key is null and pr.scope_type = 'ALL')
       or (pr.scope_type = 'COUNTRY' and pr.country_key = p.country_key))
group by pr.stock_code, pr.product_description
order by net_revenue desc, pr.stock_code
limit 10;
