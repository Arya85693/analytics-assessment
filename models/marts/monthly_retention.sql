-- Monthly customer retention. Grain: activity_month x scope_type x country_key on the same
-- dense grid as monthly_revenue.
--
-- Active = identified customer with at least one eligible paid merchandise sale in the
-- calendar month (fct_customer_month.is_purchase_active). For month m:
--   prior_month_customers (denominator) = customers active in calendar month m - 1
--   retained_customers    (numerator)   = those also active in month m
--   retention_rate = numerator / denominator; NULL for the first observed month and when
--   the denominator is 0.
-- Global scope deduplicates customers across countries; country scope requires purchases
-- in that same country in both months. Every row is computed from full history, so the
-- prior month is available even when a display filter starts at month m.

with active as (

    select distinct customer_id, activity_month, country_key
    from {{ ref('fct_customer_month') }}
    where is_purchase_active

),

membership as (

    select distinct 'ALL' as scope_type, '__ALL__' as country_key, customer_id, activity_month
    from active
    union all
    select 'COUNTRY' as scope_type, country_key, customer_id, activity_month
    from active

),

grid as (

    select
        revenue_month as activity_month,
        scope_type,
        country_key,
        is_partial_month,
        revenue_month = min(revenue_month) over () as is_first_observed_month
    from {{ ref('monthly_revenue') }}

),

active_counts as (

    select scope_type, country_key, activity_month, count(*) as customers
    from membership
    group by 1, 2, 3

),

retained_counts as (

    -- customers active in month m-1 (prv) who are also active in month m (cur)
    select cur.scope_type, cur.country_key, cur.activity_month, count(*) as customers
    from membership as prv
    join membership as cur
        on  cur.scope_type     = prv.scope_type
        and cur.country_key    = prv.country_key
        and cur.customer_id    = prv.customer_id
        and cur.activity_month = cast(prv.activity_month + interval 1 month as date)
    group by 1, 2, 3

),

counts as (

    select
        g.activity_month,
        g.scope_type,
        g.country_key,
        g.is_partial_month,
        g.is_first_observed_month,
        coalesce(cur.customers, 0)  as current_month_customers,
        coalesce(prv.customers, 0)  as prior_month_customers,
        coalesce(ret.customers, 0)  as retained_customers
    from grid as g
    left join active_counts as cur
        on cur.scope_type = g.scope_type and cur.country_key = g.country_key
       and cur.activity_month = g.activity_month
    left join active_counts as prv
        on prv.scope_type = g.scope_type and prv.country_key = g.country_key
       and prv.activity_month = cast(g.activity_month - interval 1 month as date)
    left join retained_counts as ret
        on ret.scope_type = g.scope_type and ret.country_key = g.country_key
       and ret.activity_month = g.activity_month

)

select
    c.activity_month,
    c.scope_type,
    c.country_key,
    c.current_month_customers,
    case when c.is_first_observed_month then null else c.prior_month_customers end
                                                                    as prior_month_customers,
    case when c.is_first_observed_month then null else c.retained_customers end
                                                                    as retained_customers,
    case
        when c.is_first_observed_month or c.prior_month_customers = 0 then null
        else cast(c.retained_customers as double) / c.prior_month_customers
    end                                                             as retention_rate,
    c.is_first_observed_month,
    c.is_partial_month,
    coalesce(p.is_partial_month, false)                             as prior_month_is_partial,
    (select min(source_run_id) from {{ ref('fct_customer_month') }}) as source_run_id
from counts as c
left join {{ ref('monthly_revenue') }} as p
    on  p.revenue_month = cast(c.activity_month - interval 1 month as date)
    and p.scope_type    = c.scope_type
    and p.country_key   = c.country_key
