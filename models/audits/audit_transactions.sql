-- Classification and money bridge. Grain: transaction_class x stock_code_group, where
-- stock_code_group is the individual stock code for non-merchandise rows and
-- '__MERCHANDISE__' for merchandise rows. Summing signed_line_value over all rows gives
-- the raw signed total; over contributes_to_net_revenue rows it gives net revenue.

select
    transaction_class,
    case when is_merchandise then '__MERCHANDISE__' else stock_code end     as stock_code_group,
    is_merchandise,
    non_merchandise_category,
    is_revenue_eligible                                                     as contributes_to_net_revenue,
    any_value(exclusion_reason)                                             as exclusion_reason,
    count(*)                                                                as row_count,
    count(*) filter (where not is_identified_customer)                      as anonymous_row_count,
    cast(sum(line_amount) as decimal(24, 6))                                as signed_line_value,
    cast(coalesce(sum(line_amount) filter (where line_amount > 0), 0) as decimal(24, 6))
                                                                            as positive_line_value,
    cast(coalesce(sum(line_amount) filter (where line_amount < 0), 0) as decimal(24, 6))
                                                                            as negative_line_value,
    mode(description)                                                       as most_common_description,
    min(invoice_ts)                                                         as first_invoice_ts,
    max(invoice_ts)                                                         as last_invoice_ts
from {{ ref('stg_transactions') }}
group by 1, 2, 3, 4, 5
