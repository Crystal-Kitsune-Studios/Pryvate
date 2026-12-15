-- Run in the Supabase SQL Editor as the project owner. Nothing is retained.
begin;

insert into auth.users (id, aud, role, email, encrypted_password, email_confirmed_at)
values
  ('db6381dc-8fa9-4ad0-9f48-08ca88c4da01', 'authenticated', 'authenticated', 'getting-started-a@example.invalid', '', now()),
  ('db6381dc-8fa9-4ad0-9f48-08ca88c4da02', 'authenticated', 'authenticated', 'getting-started-b@example.invalid', '', now());
insert into auth.mfa_factors (id, user_id, factor_type, status, created_at, updated_at)
values ('db6381dc-8fa9-4ad0-9f48-08ca88c4da03', 'db6381dc-8fa9-4ad0-9f48-08ca88c4da01', 'totp', 'verified', now(), now());
insert into public.pryvate_getting_started (user_id, step, completed)
values
  ('db6381dc-8fa9-4ad0-9f48-08ca88c4da01', 'privacy', true),
  ('db6381dc-8fa9-4ad0-9f48-08ca88c4da02', 'privacy', true);

set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"db6381dc-8fa9-4ad0-9f48-08ca88c4da01","role":"authenticated","aal":"aal1"}', true);
do $$
declare n integer; denied boolean := false;
begin
  select count(*) into n from public.pryvate_getting_started;
  if n <> 0 then raise exception 'Unverified MFA could read progress'; end if;
  begin
    insert into public.pryvate_getting_started (step, completed) values ('search', true);
  exception when insufficient_privilege then denied := true;
  end;
  if not denied then raise exception 'Unverified MFA could write progress'; end if;
end $$;

select set_config('request.jwt.claims', '{"sub":"db6381dc-8fa9-4ad0-9f48-08ca88c4da01","role":"authenticated","aal":"aal2"}', true);
do $$
declare n integer; denied boolean := false;
begin
  select count(*) into n from public.pryvate_getting_started;
  if n <> 1 then raise exception 'User could not see only their own progress'; end if;
  update public.pryvate_getting_started set completed = false
    where user_id = 'db6381dc-8fa9-4ad0-9f48-08ca88c4da02';
  get diagnostics n = row_count;
  if n <> 0 then raise exception 'User could update another user’s progress'; end if;
  begin
    insert into public.pryvate_getting_started (user_id, step, completed)
      values ('db6381dc-8fa9-4ad0-9f48-08ca88c4da02', 'search', true);
  exception when insufficient_privilege then denied := true;
  end;
  if not denied then raise exception 'User could create another user’s progress'; end if;
  insert into public.pryvate_getting_started (step, completed) values ('search', true)
    on conflict (user_id, step) do update set completed = excluded.completed;
  insert into public.pryvate_getting_started (step, completed) values ('search', false)
    on conflict (user_id, step) do update set completed = excluded.completed;
  if not exists (select 1 from public.pryvate_getting_started where step = 'search' and not completed) then
    raise exception 'User could not update their own progress';
  end if;
end $$;

select set_config('request.jwt.claims', '{"sub":"db6381dc-8fa9-4ad0-9f48-08ca88c4da02","role":"authenticated","aal":"aal1"}', true);
do $$
declare n integer;
begin
  select count(*) into n from public.pryvate_getting_started;
  if n <> 1 or not exists (select 1 from public.pryvate_getting_started where step = 'privacy' and completed) then
    raise exception 'Other user’s progress was exposed or changed';
  end if;
end $$;

reset role;
set local role anon;
do $$
declare denied boolean := false;
begin
  begin
    perform count(*) from public.pryvate_getting_started;
  exception when insufficient_privilege then denied := true;
  end;
  if not denied then raise exception 'Anonymous role could read progress'; end if;
end $$;

reset role;
delete from auth.users where id = 'db6381dc-8fa9-4ad0-9f48-08ca88c4da01';
do $$
begin
  if exists (select 1 from public.pryvate_getting_started where user_id = 'db6381dc-8fa9-4ad0-9f48-08ca88c4da01') then
    raise exception 'Account deletion did not remove progress';
  end if;
end $$;
rollback;
select 'Getting-started isolation checks passed; transaction rolled back.' as result;
