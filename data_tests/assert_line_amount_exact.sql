-- line_amount must equal Quantity x UnitPrice exactly (no rounding at any precision).
select source_row_number, quantity, unit_price, line_amount
from {{ ref('stg_transactions') }}
where line_amount <> cast(quantity as decimal(38, 0)) * unit_price
