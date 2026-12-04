-- One row per raw source row (no rows dropped). Normalizes identifiers and applies
-- the single canonical, ordered transaction classification (PROJECT_MASTER.md v1.1).
-- Every downstream model takes transaction_class from here; it is defined nowhere else.

with source as (

    select * from {{ source('raw', 'source_transactions') }}

),

special_codes as (

    select * from {{ ref('special_stock_codes') }}

),

normalized as (

    select
        source_row_number,
        source_file_sha256,
        run_id                                              as source_run_id,

        "InvoiceNo"                                         as invoice_no_raw,
        upper(trim("InvoiceNo"))                            as invoice_no,
        "StockCode"                                         as stock_code_raw,
        upper(trim("StockCode"))                            as stock_code,
        nullif(trim("Description"), '')                     as description,

        "Quantity"                                          as quantity,
        "UnitPrice"                                         as unit_price,          -- DECIMAL(18,6)
        -- Exact signed line value. DECIMAL(24,0) x DECIMAL(18,6) yields DECIMAL(38,6),
        -- so the cast to DECIMAL(24,6) never rounds; overflow raises an error.
        cast(cast("Quantity" as decimal(24, 0)) * "UnitPrice" as decimal(24, 6))
                                                            as line_amount,

        "InvoiceDate"                                       as invoice_ts,
        cast("InvoiceDate" as date)                         as invoice_date,
        cast(date_trunc('month', "InvoiceDate") as date)    as invoice_month,

        nullif(trim("CustomerID"), '')                      as customer_id,
        coalesce(nullif(trim("Country"), ''), '__UNKNOWN__') as country_key

    from source

),

flagged as (

    select
        n.*,
        starts_with(n.invoice_no, 'C')                      as is_cancellation_invoice,
        regexp_full_match(n.invoice_no, '[0-9]+')           as is_numeric_invoice,
        n.customer_id is not null                           as is_identified_customer,
        -- Approved merchandise allow-patterns: dataset heuristics, not a product catalog.
        case
            when regexp_full_match(n.stock_code, '[0-9]{5}[A-Z]*')                  then 'numeric_product_code'
            when regexp_full_match(n.stock_code, 'DCGS(SGIRL|SBOY|[0-9]{4}[A-Z]*)') then 'dcgs_product_code'
        end                                                 as merchandise_rule,
        sc.special_code_category,
        sc.exclusion_reason                                 as special_code_reason
    from normalized as n
    left join special_codes as sc
        on n.stock_code = sc.stock_code

),

classified as (

    select
        *,
        merchandise_rule is not null                        as is_merchandise,
        case
            when merchandise_rule is not null then null
            else coalesce(special_code_category, 'unrecognized_code')
        end                                                 as non_merchandise_category,
        -- Ordered classification: the first matching rule wins.
        case
            when merchandise_rule is null                              then 'non_merchandise'
            when unit_price < 0                                        then 'negative_price_adjustment'
            when unit_price = 0                                        then 'zero_value'
            when quantity > 0 and is_numeric_invoice                   then 'sale'
            when quantity < 0 and is_cancellation_invoice              then 'return'
            when quantity < 0 and not is_cancellation_invoice          then 'inventory_adjustment'
            else 'unclassified'
        end                                                 as transaction_class
    from flagged

)

select
    source_row_number,
    source_file_sha256,
    source_run_id,
    invoice_no_raw,
    invoice_no,
    is_cancellation_invoice,
    is_numeric_invoice,
    stock_code_raw,
    stock_code,
    description,
    quantity,
    unit_price,
    line_amount,
    invoice_ts,
    invoice_date,
    invoice_month,
    customer_id,
    is_identified_customer,
    country_key,
    is_merchandise,
    merchandise_rule,
    non_merchandise_category,
    transaction_class,
    transaction_class in ('sale', 'return')                 as is_revenue_eligible,
    transaction_class = 'sale'                              as is_purchase_activity,
    case transaction_class
        when 'sale'   then null
        when 'return' then null
        when 'non_merchandise' then coalesce(
            special_code_reason,
            'Stock code matches no merchandise pattern and is not a recognized special code')
        when 'negative_price_adjustment' then 'Negative unit price: an adjustment, not paid merchandise'
        when 'zero_value'                then 'Zero unit price: no paid value'
        when 'inventory_adjustment'      then 'Negative quantity on a non-cancellation invoice: stock adjustment, not a customer return'
        else 'Matches no approved transaction class; requires review'
    end                                                     as exclusion_reason
from classified
