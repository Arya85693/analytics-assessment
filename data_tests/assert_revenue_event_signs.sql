-- Sales are strictly positive and returns strictly negative; split columns agree.
select source_row_number, event_type, revenue_amount
from {{ ref('int_revenue_events') }}
where (event_type = 'sale'   and not (revenue_amount > 0 and gross_sales_amount = revenue_amount and return_amount_abs = 0))
   or (event_type = 'return' and not (revenue_amount < 0 and return_amount_abs = -revenue_amount and gross_sales_amount = 0))
   or unit_price <= 0
