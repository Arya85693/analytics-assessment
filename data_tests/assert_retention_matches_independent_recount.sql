-- Recounts every retention numerator and denominator directly from the sale events (not
-- from fct_customer_month) using EXISTS, and checks rates, bounds and undefined values.
with act as (
    select distinct customer_id, invoice_month as m, country_key as k
    from {{ ref('int_revenue_events') }}
    where event_type = 'sale' and is_identified_customer
),
global_act as (select distinct customer_id, m from act),
first_month as (select min(invoice_month) as fm from {{ ref('stg_transactions') }}),
expected as (
    select
        r.activity_month, r.scope_type, r.country_key,
        case when r.scope_type = 'ALL'
             then (select count(*) from global_act as p where p.m = r.activity_month - interval 1 month)
             else (select count(*) from act as p where p.k = r.country_key and p.m = r.activity_month - interval 1 month)
        end as den,
        case when r.scope_type = 'ALL'
             then (select count(*) from global_act as p
                   where p.m = r.activity_month - interval 1 month
                     and exists (select 1 from global_act as c where c.customer_id = p.customer_id and c.m = r.activity_month))
             else (select count(*) from act as p
                   where p.k = r.country_key and p.m = r.activity_month - interval 1 month
                     and exists (select 1 from act as c where c.customer_id = p.customer_id and c.k = p.k and c.m = r.activity_month))
        end as num
    from {{ ref('monthly_retention') }} as r
),
keys as (
    select activity_month, scope_type, country_key, count(*) as c
    from {{ ref('monthly_retention') }} group by 1, 2, 3
)
select 'retention mismatch at ' || r.activity_month || ' ' || r.scope_type || ' ' || r.country_key as failure
from {{ ref('monthly_retention') }} as r
join expected as e using (activity_month, scope_type, country_key)
cross join first_month as f
where (r.activity_month = f.fm and (r.retention_rate is not null or r.prior_month_customers is not null
                                    or r.retained_customers is not null or not r.is_first_observed_month))
   or (r.activity_month <> f.fm and (r.prior_month_customers <> e.den or r.retained_customers <> e.num
                                     or r.is_first_observed_month))
   or (r.activity_month <> f.fm and e.den = 0 and r.retention_rate is not null)
   or (r.activity_month <> f.fm and e.den > 0 and abs(r.retention_rate - cast(e.num as double) / e.den) > 1e-12)
   or r.retained_customers > r.prior_month_customers
   or r.retained_customers > r.current_month_customers
   or r.retention_rate < 0 or r.retention_rate > 1
union all
select 'duplicate key ' || activity_month || ' ' || scope_type || ' ' || country_key from keys where c > 1
