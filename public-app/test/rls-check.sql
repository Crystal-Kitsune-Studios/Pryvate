-- Run in the Supabase SQL Editor as the project owner. Nothing is retained.
begin;

insert into auth.users (id, aud, role, email, encrypted_password, email_confirmed_at)
values
  ('14339d14-40fa-43b7-9c44-f9666011449a', 'authenticated', 'authenticated', 'rls-a-14339d14@example.invalid', '', now()),
  ('c15a9c35-2404-4f82-a270-e9d5a78c124e', 'authenticated', 'authenticated', 'rls-b-c15a9c35@example.invalid', '', now());

insert into public.pryvate_checklist (id, user_id, broker, optout_url)
values
  ('da09c587-520b-42bd-a157-44ffb706b240', '14339d14-40fa-43b7-9c44-f9666011449a', 'Test A', 'https://example.invalid/optout'),
  ('acb4b17a-3075-43cc-888e-5a3d8d0b1830', 'c15a9c35-2404-4f82-a270-e9d5a78c124e', 'Test B', 'https://example.invalid/optout');

set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"14339d14-40fa-43b7-9c44-f9666011449a","role":"authenticated"}', true);
select set_config('request.jwt.claim.sub', '14339d14-40fa-43b7-9c44-f9666011449a', true);

do $$
declare n integer; denied boolean;
begin
  select count(*) into n from public.pryvate_checklist;
  if n <> 1 then raise exception 'Authenticated user must see only their own row'; end if;

  update public.pryvate_checklist set broker = 'Changed' where id = 'acb4b17a-3075-43cc-888e-5a3d8d0b1830';
  get diagnostics n = row_count;
  if n <> 0 then raise exception 'User could update another user’s row'; end if;
  update public.pryvate_checklist set follow_up_date = '2026-12-01' where id = 'acb4b17a-3075-43cc-888e-5a3d8d0b1830';
  get diagnostics n = row_count;
  if n <> 0 then raise exception 'User could update another user’s follow-up date'; end if;

  delete from public.pryvate_checklist where id = 'acb4b17a-3075-43cc-888e-5a3d8d0b1830';
  get diagnostics n = row_count;
  if n <> 0 then raise exception 'User could delete another user’s row'; end if;

  denied := false;
  begin
    insert into public.pryvate_checklist (user_id, broker, optout_url)
      values ('c15a9c35-2404-4f82-a270-e9d5a78c124e', 'Invalid', 'https://example.invalid');
  exception when insufficient_privilege then denied := true;
  end;
  if not denied then raise exception 'User could insert a row for another user'; end if;

  denied := false;
  begin
    update public.pryvate_checklist set user_id = 'c15a9c35-2404-4f82-a270-e9d5a78c124e'
      where id = 'da09c587-520b-42bd-a157-44ffb706b240';
  exception when insufficient_privilege then denied := true;
  end;
  if not denied then raise exception 'User could transfer a row to another user'; end if;

  insert into public.pryvate_checklist (broker, optout_url) values ('Own', 'https://example.invalid');
  update public.pryvate_checklist set status = 'submitted', follow_up_date = '2026-12-01' where id = 'da09c587-520b-42bd-a157-44ffb706b240';
  get diagnostics n = row_count;
  if n <> 1 then raise exception 'User could not update their own row'; end if;
  delete from public.pryvate_checklist where id = 'da09c587-520b-42bd-a157-44ffb706b240';
  get diagnostics n = row_count;
  if n <> 1 then raise exception 'User could not delete their own row'; end if;
end $$;

reset role;
set local role anon;
do $$
declare denied boolean := false;
begin
  begin
    perform count(*) from public.pryvate_checklist;
  exception when insufficient_privilege then denied := true;
  end;
  if not denied then raise exception 'Anonymous role could read the checklist table'; end if;
end $$;

reset role;
do $$
begin
  if not exists (select 1 from public.pryvate_checklist where id = 'acb4b17a-3075-43cc-888e-5a3d8d0b1830') then
    raise exception 'Other user’s row was changed or removed';
  end if;
end $$;
rollback;
select 'Pryvate isolation checks passed; transaction rolled back.' as result;
