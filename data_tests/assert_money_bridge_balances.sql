-- Classification bridge: audit rows account for every staged row and the full raw signed
-- total; eligible audit value equals the revenue events; gross - returns = net.
with raw_total as (
    select count(*) as n, sum(cast("Quantity" as decimal(38, 0)) * "UnitPrice") as v
    from {{ source('raw', 'source_transactions') }}
),
audit as (
    select sum(row_count) as n,
           sum(signed_line_value) as v,
           sum(signed_line_value) filter (where contributes_to_net_revenue) as eligible_v
    from {{ ref('audit_transactions') }}
),
events as (
    select sum(revenue_amount) as net, sum(gross_sales_amount) as gross, sum(return_amount_abs) as returns
    from {{ ref('int_revenue_events') }}
)
select 'audit row count <> raw row count' as failure from raw_total, audit where audit.n <> raw_total.n
union all
select 'audit signed value <> raw signed value' from raw_total, audit where audit.v <> raw_total.v
union all
select 'eligible audit value <> revenue events' from audit, events where coalesce(audit.eligible_v, 0) <> coalesce(events.net, 0)
union all
select 'gross - returns <> net' from events where coalesce(events.gross, 0) - coalesce(events.returns, 0) <> coalesce(events.net, 0)
