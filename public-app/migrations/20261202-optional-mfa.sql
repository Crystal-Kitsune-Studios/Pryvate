-- Apply before deploying the 2FA-enabled API and frontend.
begin;

create or replace function public.pryvate_mfa_authorized()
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

commit;
