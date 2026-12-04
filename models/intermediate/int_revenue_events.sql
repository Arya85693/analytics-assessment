-- One row per revenue-eligible source row: merchandise sales and recorded returns.
-- revenue_amount is signed (sales positive, returns negative). Returns post in the
-- month they were recorded; they are not linked back to the original purchase.

select
    source_row_number,
    source_run_id,
    source_file_sha256,
    invoice_no,
    stock_code,
    description,
    invoice_ts,
    invoice_date,
    invoice_month,
    customer_id,
    is_identified_customer,
    country_key,
    transaction_class                                                       as event_type,
    quantity,
    unit_price,
    line_amount                                                             as revenue_amount,
    cast(case when transaction_class = 'sale'   then line_amount  else 0 end as decimal(24, 6))
                                                                            as gross_sales_amount,
    cast(case when transaction_class = 'return' then -line_amount else 0 end as decimal(24, 6))
                                                                            as return_amount_abs
from {{ ref('stg_transactions') }}
where is_revenue_eligible
