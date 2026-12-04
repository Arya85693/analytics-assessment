-- fct_orders has exactly one row per invoice with eligible sale lines, and its value,
-- timestamp, customer and country agree with those sale lines. No return invoices.
with sales as (
    select * from {{ ref('int_revenue_events') }} where event_type = 'sale'
),
per_invoice as (
    select invoice_no, min(invoice_ts) as ts, sum(revenue_amount) as v, count(*) as lines,
           count(distinct customer_id) as customers, count(distinct country_key) as countries
    from sales group by 1
),
totals as (
    select (select count(*) from {{ ref('fct_orders') }})                 as orders,
           (select sum(order_value) from {{ ref('fct_orders') }})         as order_value,
           (select count(distinct invoice_no) from sales)                 as invoices,
           (select sum(revenue_amount) from sales)                        as gross
)
select 'order totals differ from sale events' as failure
from totals where orders <> invoices or order_value <> gross
union all
select 'invoice mismatch ' || p.invoice_no
from per_invoice as p
left join {{ ref('fct_orders') }} as f on f.invoice_no = p.invoice_no
where f.invoice_no is null
   or f.order_ts <> p.ts or f.order_value <> p.v or f.sale_line_count <> p.lines
   or (p.customers = 0) <> (f.customer_status = 'anonymous')
   or (p.customers = 1) <> (f.customer_status = 'identified')
   or (p.customers = 1) <> (f.customer_id is not null)
   or (p.countries = 1) <> (f.order_country_key <> '__CONFLICTED__')
union all
select 'return invoice or non-positive order ' || invoice_no
from {{ ref('fct_orders') }}
where starts_with(invoice_no, 'C') or order_value <= 0
