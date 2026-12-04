-- Product revenue. Grain: revenue_month x scope_type x country_key x stock_code (sparse:
-- only combinations with eligible activity). Signed: sales minus returns in their recorded
-- month; anonymous transactions included. COUNTRY scope uses the sale-line country.
--
-- Rankings must aggregate the selected months and scope first, then order by
-- net_revenue DESC, stock_code ASC (see metrics_definitions.sql). The description comes
-- from dim_products, joined on stock_code (one row per key, so no fan-out).

with events as (

    select * from {{ ref('int_revenue_events') }}

),

event_scopes as (

    select invoice_month, 'ALL' as scope_type, '__ALL__' as country_key,
           stock_code, event_type, quantity, gross_sales_amount, return_amount_abs, revenue_amount
    from events
    union all
    select invoice_month, 'COUNTRY' as scope_type, country_key,
           stock_code, event_type, quantity, gross_sales_amount, return_amount_abs, revenue_amount
    from events

),

aggregated as (

    select
        invoice_month                                               as revenue_month,
        scope_type,
        country_key,
        stock_code,
        cast(sum(gross_sales_amount) as decimal(24, 6))             as gross_sales,
        cast(sum(return_amount_abs) as decimal(24, 6))              as return_amount_abs,
        cast(sum(revenue_amount) as decimal(24, 6))                 as net_revenue,
        coalesce(sum(quantity) filter (where event_type = 'sale'), 0)     as quantity_sold,
        coalesce(-sum(quantity) filter (where event_type = 'return'), 0)  as quantity_returned,
        count(*) filter (where event_type = 'sale')                 as sale_line_count,
        count(*) filter (where event_type = 'return')               as return_line_count
    from event_scopes
    group by 1, 2, 3, 4

)

select
    a.*,
    p.product_description,
    (select min(source_run_id) from events)                         as source_run_id
from aggregated as a
left join {{ ref('dim_products') }} as p
    on p.stock_code = a.stock_code
