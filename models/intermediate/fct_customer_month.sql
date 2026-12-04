-- One row per identified customer x calendar month x sale-line country with any eligible
-- merchandise activity (sales and/or returns). Anonymous rows are excluded.
--
-- Two consumers:
--   * retention uses rows where is_purchase_active (at least one eligible paid sale);
--     returns-only and zero-value activity never count as purchase activity.
--   * observed customer revenue sums net_revenue over any period/country filter and
--     then aggregates to one row per customer.

select
    customer_id,
    invoice_month                                                   as activity_month,
    country_key,
    cast(sum(revenue_amount) as decimal(24, 6))                     as net_revenue,
    cast(sum(gross_sales_amount) as decimal(24, 6))                 as gross_sales,
    cast(sum(return_amount_abs) as decimal(24, 6))                  as return_amount_abs,
    count(*) filter (where event_type = 'sale')                     as sale_line_count,
    count(*) filter (where event_type = 'return')                   as return_line_count,
    count(distinct invoice_no) filter (where event_type = 'sale')   as purchase_order_count,
    count(*) filter (where event_type = 'sale') > 0                 as is_purchase_active,
    min(source_run_id)                                              as source_run_id
from {{ ref('int_revenue_events') }}
where is_identified_customer
group by customer_id, invoice_month, country_key
