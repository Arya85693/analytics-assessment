-- Observed customer revenue over the full observed dataset. Grain: one row per identified
-- customer with at least one eligible merchandise sale or return.
--
-- net_revenue = signed eligible merchandise revenue (sales minus returns). It can be negative
-- (e.g. returns-only customers). This is observed historical revenue, not a predictive
-- lifetime value. For a selected period or country, aggregate fct_customer_month to one
-- row per customer first (see metrics_definitions.sql); do not filter this table.

select
    customer_id,
    cast(sum(net_revenue) as decimal(24, 6))        as net_revenue,
    cast(sum(gross_sales) as decimal(24, 6))        as gross_sales,
    cast(sum(return_amount_abs) as decimal(24, 6))  as return_amount_abs,
    sum(sale_line_count)                            as sale_line_count,
    sum(return_line_count)                          as return_line_count,
    sum(purchase_order_count)                       as purchase_order_count,
    count(distinct activity_month) filter (where is_purchase_active)
                                                    as purchase_month_count,
    count(distinct country_key)                     as country_count,
    min(activity_month)                             as first_activity_month,
    max(activity_month)                             as last_activity_month,
    not bool_or(is_purchase_active)                 as is_returns_only,
    min(source_run_id)                              as source_run_id
from {{ ref('fct_customer_month') }}
group by customer_id
