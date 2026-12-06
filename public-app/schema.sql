-- Run in a new Supabase project before enabling public access.
begin;

create table public.pryvate_checklist (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
  broker text not null check (char_length(broker) between 1 and 100),
  listing_url text not null default '' check (char_length(listing_url) <= 1500),
  optout_url text not null check (char_length(optout_url) between 1 and 1500),
  status text not null default 'not started'
    check (status in ('not started', 'submitted', 'removed', 'reappeared')),
  follow_up_date date,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.pryvate_checklist enable row level security;
revoke all on public.pryvate_checklist from public, anon, authenticated;
grant select, insert, update, delete on public.pryvate_checklist to authenticated;

create policy "select own checklist" on public.pryvate_checklist
  for select to authenticated using ((select auth.uid()) = user_id);
create policy "insert own checklist" on public.pryvate_checklist
  for insert to authenticated with check ((select auth.uid()) = user_id);
create policy "update own checklist" on public.pryvate_checklist
  for update to authenticated using ((select auth.uid()) = user_id)
  with check ((select auth.uid()) = user_id);
create policy "delete own checklist" on public.pryvate_checklist
  for delete to authenticated using ((select auth.uid()) = user_id);

create function public.pryvate_mfa_authorized()
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select auth.uid() is not null
    and (coalesce(auth.jwt()->>'aal' = 'aal2', false)
      or not exists (
        select 1 from auth.mfa_factors
        where user_id = auth.uid() and status = 'verified'
      ));
$$;
revoke all on function public.pryvate_mfa_authorized() from public, anon, authenticated;
grant execute on function public.pryvate_mfa_authorized() to authenticated;
create policy "require enrolled MFA" on public.pryvate_checklist
  as restrictive for all to authenticated
  using ((select public.pryvate_mfa_authorized()))
  with check ((select public.pryvate_mfa_authorized()));

create table public.pryvate_getting_started (
  user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
  step text not null check (step in ('privacy', 'search', 'entry')),
  completed boolean not null default false,
  primary key (user_id, step)
);
alter table public.pryvate_getting_started enable row level security;
revoke all on public.pryvate_getting_started from public, anon, authenticated;
grant select, insert, update on public.pryvate_getting_started to authenticated;
create policy "select own getting started" on public.pryvate_getting_started
  for select to authenticated using ((select auth.uid()) = user_id);
create policy "insert own getting started" on public.pryvate_getting_started
  for insert to authenticated with check ((select auth.uid()) = user_id);
create policy "update own getting started" on public.pryvate_getting_started
  for update to authenticated using ((select auth.uid()) = user_id)
  with check ((select auth.uid()) = user_id);
create policy "require enrolled MFA" on public.pryvate_getting_started
  as restrictive for all to authenticated
  using ((select public.pryvate_mfa_authorized()))
  with check ((select public.pryvate_mfa_authorized()));

create index pryvate_checklist_user_id_idx on public.pryvate_checklist(user_id);
commit;
