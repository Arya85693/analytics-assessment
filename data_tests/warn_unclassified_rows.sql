-- Visibility check: rows that match no approved class need review (warning, not failure).
{{ config(severity='warn') }}
select source_row_number, invoice_no, stock_code, quantity, unit_price
from {{ ref('stg_transactions') }}
where transaction_class = 'unclassified'
