-- fct_customer_month: unique grain; net revenue equals identified eligible events; the
-- purchase flag means "has a paid sale"; purchase-active rows match sale customer-months.
with cm as (select * from {{ ref('fct_customer_month') }}),
keys as (select customer_id, activity_month, country_key, count(*) as c from cm group by 1, 2, 3),
events as (
    select sum(revenue_amount) as net from {{ ref('int_revenue_events') }} where is_identified_customer
),
sale_customer_months as (
    select count(*) as n from (
        select distinct customer_id, invoice_month, country_key
        from {{ ref('int_revenue_events') }}
        where event_type = 'sale' and is_identified_customer
    )
)
select 'duplicate key ' || customer_id || ' ' || activity_month || ' ' || country_key as failure
from keys where c > 1
union all
select 'net revenue differs from identified events'
from (select sum(net_revenue) as net from cm) as a, events where a.net <> events.net
union all
select 'inconsistent row ' || customer_id || ' ' || activity_month
from cm
where is_purchase_active <> (sale_line_count > 0) or net_revenue <> gross_sales - return_amount_abs
union all
select 'purchase-active rows differ from sale customer-months'
from (select count(*) as n from cm where is_purchase_active) as a, sale_customer_months as b
where a.n <> b.n
