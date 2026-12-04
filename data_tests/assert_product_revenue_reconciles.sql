-- product_revenue: unique grain, no fan-out from the dim_products join, each scope and
-- each product reconciles to the revenue events, and country scope sums to global scope.
with pr as (select * from {{ ref('product_revenue') }}),
events_total as (
    select sum(revenue_amount) as v, count(*) filter (where event_type = 'sale') as sale_lines
    from {{ ref('int_revenue_events') }}
),
by_scope as (select scope_type, sum(net_revenue) as v, sum(sale_line_count) as sale_lines from pr group by 1),
events_by_product as (
    select stock_code, sum(revenue_amount) as net from {{ ref('int_revenue_events') }} group by 1
),
all_by_product as (select stock_code, sum(net_revenue) as net from pr where scope_type = 'ALL' group by 1),
country_by_product as (select stock_code, sum(net_revenue) as net from pr where scope_type = 'COUNTRY' group by 1),
keys as (select revenue_month, scope_type, country_key, stock_code, count(*) as c from pr group by 1, 2, 3, 4)
select scope_type || ' scope total differs from events' as failure
from by_scope, events_total where by_scope.v <> events_total.v or by_scope.sale_lines <> events_total.sale_lines
union all
select 'product total differs from events: ' || coalesce(e.stock_code, a.stock_code)
from events_by_product as e
full join all_by_product as a on a.stock_code = e.stock_code
where a.net is distinct from e.net
union all
select 'country split differs from global: ' || coalesce(a.stock_code, c.stock_code)
from all_by_product as a
full join country_by_product as c on c.stock_code = a.stock_code
where a.net is distinct from c.net
union all
select 'net <> gross - returns: ' || stock_code from pr where net_revenue <> gross_sales - return_amount_abs
union all
select 'duplicate key ' || stock_code from keys where c > 1
