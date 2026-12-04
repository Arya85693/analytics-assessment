-- Monthly net paid merchandise revenue. Grain: revenue_month x scope_type x country_key.
-- Dense grid: every observed month for the global scope ('ALL' / '__ALL__') and for
-- every country present in the source, with zero revenue where nothing was recorded.
-- Country scope uses the sale-line country. Anonymous revenue is included.
--
-- Coverage is source-relative: a month is complete when the source's observed date span
-- covers it from its first to its last calendar day. Observed coverage does not prove
-- every original transaction was collected.

with events as (

    select * from {{ ref('int_revenue_events') }}

),

source_bounds as (

    select
        min(invoice_date)   as source_first_date,
        max(invoice_date)   as source_last_date,
        min(invoice_month)  as first_month,
        max(invoice_month)  as last_month,
        min(source_run_id)  as source_run_id
    from {{ ref('stg_transactions') }}

),

months as (

    select cast(unnest(generate_series(first_month, last_month, interval 1 month)) as date) as revenue_month
    from source_bounds

),

scopes as (

    select 'ALL' as scope_type, '__ALL__' as country_key
    union all
    select distinct 'COUNTRY' as scope_type, country_key
    from {{ ref('stg_transactions') }}

),

event_scopes as (

    select invoice_month, 'ALL' as scope_type, '__ALL__' as country_key,
           event_type, is_identified_customer, gross_sales_amount, return_amount_abs, revenue_amount
    from events
    union all
    select invoice_month, 'COUNTRY' as scope_type, country_key,
           event_type, is_identified_customer, gross_sales_amount, return_amount_abs, revenue_amount
    from events

),

aggregated as (

    select
        invoice_month                                                   as revenue_month,
        scope_type,
        country_key,
        sum(gross_sales_amount)                                         as gross_merchandise_sales,
        sum(return_amount_abs)                                          as return_amount_abs,
        sum(revenue_amount)                                             as net_merchandise_revenue,
        sum(revenue_amount) filter (where is_identified_customer)       as identified_customer_net_revenue,
        sum(revenue_amount) filter (where not is_identified_customer)   as anonymous_net_revenue,
        count(*) filter (where event_type = 'sale')                     as sale_line_count,
        count(*) filter (where event_type = 'return')                   as return_line_count
    from event_scopes
    group by 1, 2, 3

)

select
    m.revenue_month,
    s.scope_type,
    s.country_key,
    cast(coalesce(a.gross_merchandise_sales, 0) as decimal(24, 6))          as gross_merchandise_sales,
    cast(coalesce(a.return_amount_abs, 0) as decimal(24, 6))                as return_amount_abs,
    cast(coalesce(a.net_merchandise_revenue, 0) as decimal(24, 6))          as net_merchandise_revenue,
    cast(coalesce(a.identified_customer_net_revenue, 0) as decimal(24, 6))  as identified_customer_net_revenue,
    cast(coalesce(a.anonymous_net_revenue, 0) as decimal(24, 6))            as anonymous_net_revenue,
    coalesce(a.sale_line_count, 0)                                          as sale_line_count,
    coalesce(a.return_line_count, 0)                                        as return_line_count,
    last_day(m.revenue_month)                                               as month_end_date,
    greatest(m.revenue_month, b.source_first_date)                          as coverage_start_date,
    least(last_day(m.revenue_month), b.source_last_date)                    as coverage_end_date,
    (b.source_first_date > m.revenue_month
        or b.source_last_date < last_day(m.revenue_month))                  as is_partial_month,
    b.source_run_id
from months as m
cross join scopes as s
cross join source_bounds as b
left join aggregated as a
    on  a.revenue_month = m.revenue_month
    and a.scope_type    = s.scope_type
    and a.country_key   = s.country_key
