-- Every raw row appears exactly once in staging, with the same provenance.
with raw_rows as (select count(*) as n from {{ source('raw', 'source_transactions') }}),
stg_rows as (select count(*) as n, count(distinct source_row_number) as ids from {{ ref('stg_transactions') }}),
unmatched as (
    select r.source_row_number
    from {{ source('raw', 'source_transactions') }} as r
    left join {{ ref('stg_transactions') }} as s
        on  s.source_row_number = r.source_row_number
        and s.source_run_id = r.run_id
        and s.source_file_sha256 = r.source_file_sha256
    where s.source_row_number is null
)
select 'row count mismatch' as failure from raw_rows, stg_rows
where raw_rows.n <> stg_rows.n or stg_rows.ids <> stg_rows.n
union all
select 'raw row missing from staging: ' || source_row_number from unmatched
