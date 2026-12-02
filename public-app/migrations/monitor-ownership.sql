-- Install only after reviewing the monitor role and testing this migration in isolation.
begin;

create role pryvate_monitor nologin nosuperuser nocreatedb nocreaterole noinherit;
create role pryvate_monitor_login login nosuperuser nocreatedb nocreaterole inherit;
grant pryvate_monitor to pryvate_monitor_login;
create schema pryvate_monitor;
revoke all on schema pryvate_monitor from public, anon, authenticated;

create function pryvate_monitor.owns_followup(owner_id uuid, entry_id uuid)
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform 1 from auth.users
    where id = owner_id and email_confirmed_at is not null
      and (banned_until is null or banned_until <= now())
    for share;
  if not found then return false; end if;

  perform 1 from public.pryvate_checklist
    where id = entry_id and user_id = owner_id
    for share;
  return found;
end
$$;

create function pryvate_monitor.account_exists(owner_id uuid)
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform 1 from auth.users where id = owner_id for share;
  return found;
end
$$;

revoke all on function pryvate_monitor.owns_followup(uuid, uuid) from public, anon, authenticated;
revoke all on function pryvate_monitor.account_exists(uuid) from public, anon, authenticated;
grant usage on schema pryvate_monitor to pryvate_monitor;
grant execute on function pryvate_monitor.owns_followup(uuid, uuid) to pryvate_monitor;
grant execute on function pryvate_monitor.account_exists(uuid) to pryvate_monitor;

commit;
