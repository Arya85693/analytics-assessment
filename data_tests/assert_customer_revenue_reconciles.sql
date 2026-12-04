-- customer_revenue: one row per identified customer with eligible activity; totals equal
-- identified eligible events and monthly_revenue's identified net; returns-only flag right.
with cr as (select count(*) as n, sum(net_revenue) as v from {{ ref('customer_revenue') }}),
events as (
    select count(distinct customer_id) as n, sum(revenue_amount) as v
    from {{ ref('int_revenue_events') }} where is_identified_customer
),
monthly as (
    select sum(identified_customer_net_revenue) as v
    from {{ ref('monthly_revenue') }} where scope_type = 'ALL'
)
select 'customer count or total differs from identified events' as failure
from cr, events where cr.n <> events.n or cr.v <> events.v
union all
select 'customer total differs from monthly_revenue identified net'
from cr, monthly where cr.v <> monthly.v
union all
select 'returns-only flag wrong for ' || customer_id
from {{ ref('customer_revenue') }} where is_returns_only <> (sale_line_count = 0)
