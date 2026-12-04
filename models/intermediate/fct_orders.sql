-- One row per qualifying purchase order: a normalized InvoiceNo with at least one eligible
-- paid merchandise sale line. Return (cancellation) invoices never qualify, and
-- non-merchandise or zero-value lines on a purchase invoice are not part of order value.
-- Customer and country are assigned only when the invoice's non-null values agree;
-- otherwise the conflict is recorded instead of picking a value.

with sales as (

    select * from {{ ref('int_revenue_events') }}
    where event_type = 'sale'

),

orders as (

    select
        invoice_no,
        min(invoice_ts)                                     as order_ts,
        count(distinct invoice_ts)                          as distinct_timestamp_count,
        count(distinct customer_id)                         as distinct_customer_count,
        count(*) filter (where customer_id is null)         as anonymous_line_count,
        count(distinct country_key)                         as distinct_country_count,
        min(customer_id)                                    as any_customer_id,
        min(country_key)                                    as any_country_key,
        count(*)                                            as sale_line_count,
        count(distinct stock_code)                          as distinct_product_count,
        sum(quantity)                                       as total_quantity,
        cast(sum(revenue_amount) as decimal(24, 6))         as order_value,
        min(source_run_id)                                  as source_run_id
    from sales
    group by invoice_no

)

select
    invoice_no,
    order_ts,
    cast(order_ts as date)                                  as order_date,
    cast(date_trunc('month', order_ts) as date)             as order_month,
    case distinct_customer_count when 1 then any_customer_id end
                                                            as customer_id,
    case
        when distinct_customer_count = 0 then 'anonymous'
        when distinct_customer_count = 1 then 'identified'
        else 'conflicted'
    end                                                     as customer_status,
    case when distinct_country_count = 1 then any_country_key else '__CONFLICTED__' end
                                                            as order_country_key,
    distinct_timestamp_count > 1                            as has_multiple_timestamps,
    distinct_customer_count,
    anonymous_line_count,
    distinct_country_count,
    sale_line_count,
    distinct_product_count,
    total_quantity,
    order_value,
    source_run_id
from orders
