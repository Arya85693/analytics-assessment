-- One row per revenue_month x scope_type x country_key; the grid is complete; the global
-- scope uses exactly the '__ALL__' key and no country scope uses it.
with keys as (
    select revenue_month, scope_type, country_key, count(*) as n
    from {{ ref('monthly_revenue') }} group by 1, 2, 3
),
shape as (
    select count(distinct revenue_month) as months,
           count(distinct scope_type || '|' || country_key) as scopes,
           count(*) as n_rows
    from {{ ref('monthly_revenue') }}
)
select 'duplicate key ' || revenue_month || ' ' || scope_type || ' ' || country_key as failure from keys where n > 1
union all
select 'grid is not months x scopes' from shape where n_rows <> months * scopes
union all
select 'bad scope key ' || scope_type || ' ' || country_key
from {{ ref('monthly_revenue') }}
where (scope_type = 'ALL') <> (country_key = '__ALL__')
