-- Monthly revenue reconciles to the revenue events at both scopes, per month and in total,
-- and every row satisfies net = gross - returns.
with events_by_month as (
    select invoice_month, sum(revenue_amount) as net, sum(gross_sales_amount) as gross, sum(return_amount_abs) as returns
    from {{ ref('int_revenue_events') }} group by 1
),
mr as (select * from {{ ref('monthly_revenue') }}),
scope_by_month as (
    select revenue_month, scope_type,
           sum(net_merchandise_revenue) as net, sum(gross_merchandise_sales) as gross, sum(return_amount_abs) as returns
    from mr group by 1, 2
)
select 'net <> gross - returns at ' || revenue_month || ' ' || country_key as failure
from mr where net_merchandise_revenue <> gross_merchandise_sales - return_amount_abs
union all
select 'identified + anonymous <> net at ' || revenue_month || ' ' || country_key
from mr where identified_customer_net_revenue + anonymous_net_revenue <> net_merchandise_revenue
union all
select scope_type || ' scope does not reconcile to events in ' || s.revenue_month
from scope_by_month as s
left join events_by_month as e on e.invoice_month = s.revenue_month
where s.net <> coalesce(e.net, 0) or s.gross <> coalesce(e.gross, 0) or s.returns <> coalesce(e.returns, 0)
union all
select 'event month missing from monthly_revenue: ' || e.invoice_month
from events_by_month as e
where not exists (select 1 from mr where mr.revenue_month = e.invoice_month)
