-- Apply once to an existing Pryvate database before deploying the updated dashboard.
alter table public.pryvate_checklist add column if not exists follow_up_date date;
