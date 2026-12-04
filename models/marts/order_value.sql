-- Average Order Value inputs. Grain: order_month x scope_type x country_key, on the same
-- dense month x scope grid as monthly_revenue. COUNTRY scope uses the order country.
--
-- AOV = total eligible purchase-order value / qualifying purchase-order count, i.e. order
-- value before subsequent returns. Numerator and denominator are exposed so any period
-- or scope selection is computed as SUM(order_value_total) / SUM(order_count), never as
-- an average of the per-row ratios.

with orders as (

    select * from {{ ref('fct_orders') }}

),

grid as (

    select revenue_month as order_month, scope_type, country_key, is_partial_month
    from {{ ref('monthly_revenue') }}
    union
    -- order countries absent from the revenue grid (only possible for '__CONFLICTED__')
    select m.revenue_month, 'COUNTRY', o.order_country_key, m.is_partial_month
    from (select distinct order_country_key from orders) as o
    cross join (select distinct revenue_month, is_partial_month from {{ ref('monthly_revenue') }}) as m

),

order_scopes as (

    select order_month, 'ALL' as scope_type, '__ALL__' as country_key, customer_status, order_value from orders
    union all
    select order_month, 'COUNTRY' as scope_type, order_country_key, customer_status, order_value from orders

),

aggregated as (

    select
        order_month,
        scope_type,
        country_key,
        count(*)                                                as order_count,
        sum(order_value)                                        as order_value_total,
        count(*) filter (where customer_status = 'identified')  as identified_order_count,
        count(*) filter (where customer_status = 'anonymous')   as anonymous_order_count
    from order_scopes
    group by 1, 2, 3

)

select
    g.order_month,
    g.scope_type,
    g.country_key,
    coalesce(a.order_count, 0)                                          as order_count,
    cast(coalesce(a.order_value_total, 0) as decimal(24, 6))            as order_value_total,
    cast(a.order_value_total / nullif(a.order_count, 0) as decimal(24, 6))
                                                                        as average_order_value,
    coalesce(a.identified_order_count, 0)                               as identified_order_count,
    coalesce(a.anonymous_order_count, 0)                                as anonymous_order_count,
    g.is_partial_month,
    (select min(source_run_id) from orders)                             as source_run_id
from grid as g
left join aggregated as a
    on  a.order_month = g.order_month
    and a.scope_type  = g.scope_type
    and a.country_key = g.country_key
