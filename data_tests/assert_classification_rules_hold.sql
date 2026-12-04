-- Re-checks each class against its defining conditions (guards against rule-order mistakes).
select source_row_number, transaction_class
from {{ ref('stg_transactions') }}
where (transaction_class = 'non_merchandise'           and is_merchandise)
   or (transaction_class <> 'non_merchandise'          and not is_merchandise)
   or (transaction_class = 'negative_price_adjustment' and not unit_price < 0)
   or (transaction_class = 'zero_value'                and not unit_price = 0)
   or (transaction_class = 'sale'   and not (unit_price > 0 and quantity > 0 and is_numeric_invoice))
   or (transaction_class = 'return' and not (unit_price > 0 and quantity < 0 and is_cancellation_invoice))
   or (transaction_class = 'inventory_adjustment'
         and not (unit_price > 0 and quantity < 0 and not is_cancellation_invoice))
   or (is_revenue_eligible <> (transaction_class in ('sale', 'return')))
   or (not is_merchandise and non_merchandise_category is null)
   or (transaction_class not in ('sale', 'return') and exclusion_reason is null)
