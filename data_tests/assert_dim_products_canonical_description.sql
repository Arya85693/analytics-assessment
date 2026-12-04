-- Recomputes each canonical description with arg_max over (timestamp, row number) instead
-- of the model's window function, and checks every merchandise code has exactly one row.
with merchandise as (
    select * from {{ ref('stg_transactions') }} where is_merchandise
),
expected as (
    select stock_code,
           arg_max(description, strftime(invoice_ts, '%Y-%m-%d %H:%M:%S') || lpad(cast(source_row_number as varchar), 12, '0'))
               as description
    from merchandise
    where transaction_class = 'sale' and description is not null
    group by 1
),
codes as (select distinct stock_code from merchandise)
select 'wrong or missing product row: ' || c.stock_code as failure
from codes as c
left join expected as e on e.stock_code = c.stock_code
left join {{ ref('dim_products') }} as d on d.stock_code = c.stock_code
where d.stock_code is null or d.product_description <> coalesce(e.description, c.stock_code)
union all
select 'product row for a non-merchandise code: ' || stock_code
from {{ ref('dim_products') }} where stock_code not in (select stock_code from codes)
