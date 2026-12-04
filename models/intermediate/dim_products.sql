-- One row per merchandise product (normalized StockCode). The canonical description is
-- taken from the most recent eligible paid sale with a non-blank description; ties on
-- timestamp go to the higher source_row_number. Products with no such sale fall back to
-- the StockCode. Revenue is never joined on description.

with merchandise as (

    select * from {{ ref('stg_transactions') }}
    where is_merchandise

),

latest_described_sale as (

    select
        stock_code,
        description,
        row_number() over (
            partition by stock_code
            order by invoice_ts desc, source_row_number desc
        ) as recency_rank
    from merchandise
    where transaction_class = 'sale' and description is not null

),

products as (

    select
        stock_code,
        min(invoice_ts) filter (where transaction_class = 'sale')   as first_sale_ts,
        max(invoice_ts) filter (where transaction_class = 'sale')   as last_sale_ts,
        count(distinct description)                                 as distinct_description_count,
        min(source_run_id)                                          as source_run_id
    from merchandise
    group by stock_code

)

select
    p.stock_code,
    coalesce(d.description, p.stock_code)                           as product_description,
    case when d.description is null then 'stock_code_fallback' else 'latest_sale' end
                                                                    as description_source,
    p.first_sale_ts,
    p.last_sale_ts,
    p.distinct_description_count,
    p.source_run_id
from products as p
left join latest_described_sale as d
    on d.stock_code = p.stock_code and d.recency_rank = 1
