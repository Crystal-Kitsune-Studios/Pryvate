-- Apply after the optional MFA migration and before deploying the matching dashboard.
begin;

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

commit;
