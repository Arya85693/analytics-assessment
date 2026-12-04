-- order_value reconciles to fct_orders per scope and per month; AOV = numerator /
-- denominator (NULL when there are no orders); unique grain; scope keys consistent.
with ov as (select * from {{ ref('order_value') }}),
orders as (select count(*) as n, sum(order_value) as v from {{ ref('fct_orders') }}),
by_scope as (select scope_type, sum(order_count) as n, sum(order_value_total) as v from ov group by 1),
by_month as (select order_month, count(*) as n, sum(order_value) as v from {{ ref('fct_orders') }} group by 1),
keys as (select order_month, scope_type, country_key, count(*) as c from ov group by 1, 2, 3)
select scope_type || ' scope differs from fct_orders' as failure
from by_scope, orders where by_scope.n <> orders.n or by_scope.v <> orders.v
union all
select 'ALL scope month differs from fct_orders: ' || b.order_month
from by_month as b
left join ov on ov.scope_type = 'ALL' and ov.order_month = b.order_month
where ov.order_count is distinct from b.n or ov.order_value_total is distinct from b.v
union all
select 'bad AOV at ' || order_month || ' ' || country_key
from ov
where (order_count = 0 and average_order_value is not null)
   or (order_count > 0 and average_order_value <> cast(order_value_total / order_count as decimal(24, 6)))
   or identified_order_count + anonymous_order_count > order_count
   or (scope_type = 'ALL') <> (country_key = '__ALL__')
union all
select 'duplicate key ' || order_month || ' ' || scope_type || ' ' || country_key from keys where c > 1
