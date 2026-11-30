-- retention_d30.sql
-- Owner: Kwame Darko (Data Platform)
-- Day-30 retention by workspace cohort month.
--
-- Changes
-- 2026-08-03  KM  Cohort includes self-serve trial workspaces from the 2026-08 cohort on (DATA-412).
--                 Earlier cohorts not restated: trial workspaces were deleted after 30 days before 2026-08.
-- 2026-05-11  KM  Active = any user login or invoice sent in days 28-30 (was login only).
-- 2026-02-02  KM  First version.

select
  to_char(w.created_at, 'YYYY-MM')                          as cohort_month,
  count(*)                                                  as workspaces_started,
  count(*) filter (where a.active_d30)                      as retained_d30,
  count(*) filter (where w.is_internal)                     as internal_started,  -- our own test and demo workspaces, drop for reporting
  count(*) filter (where w.is_internal and a.active_d30)    as internal_retained_d30,
  count(*) filter (where w.plan = 'trial')                  as trial_started,
  count(*) filter (where w.plan = 'trial' and a.active_d30) as trial_retained_d30
from workspaces w
left join workspace_activity_d30 a using (workspace_id)
where w.created_at >= '2026-04-01'
  and w.created_at <  '2026-10-01'
group by 1
order by 1;
