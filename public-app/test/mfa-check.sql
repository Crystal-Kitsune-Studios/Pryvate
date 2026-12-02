-- Run after the statements in the MFA migration, inside a transaction, then roll back.
insert into auth.users (id, aud, role, email, encrypted_password, email_confirmed_at)
values
  ('e0956e33-725f-4e84-9cf7-d7759a42e1e1', 'authenticated', 'authenticated', 'mfa-a-e0956e33@example.invalid', '', now()),
  ('e0956e33-725f-4e84-9cf7-d7759a42e1e2', 'authenticated', 'authenticated', 'mfa-b-e0956e33@example.invalid', '', now());
insert into auth.mfa_factors (id, user_id, factor_type, status, created_at, updated_at)
values
  ('e0956e33-725f-4e84-9cf7-d7759a42e1e3', 'e0956e33-725f-4e84-9cf7-d7759a42e1e1', 'totp', 'verified', now(), now()),
  ('e0956e33-725f-4e84-9cf7-d7759a42e1e4', 'e0956e33-725f-4e84-9cf7-d7759a42e1e2', 'totp', 'unverified', now(), now());
insert into public.pryvate_checklist (id, user_id, broker, optout_url)
values
  ('e0956e33-725f-4e84-9cf7-d7759a42e1e5', 'e0956e33-725f-4e84-9cf7-d7759a42e1e1', 'MFA test A', 'https://example.invalid'),
  ('e0956e33-725f-4e84-9cf7-d7759a42e1e6', 'e0956e33-725f-4e84-9cf7-d7759a42e1e2', 'MFA test B', 'https://example.invalid');

set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"e0956e33-725f-4e84-9cf7-d7759a42e1e1","role":"authenticated","aal":"aal1"}', true);
do $$
declare n integer; denied boolean := false;
begin
  if public.pryvate_mfa_authorized() then raise exception 'AAL1 with a verified factor was allowed'; end if;
  select count(*) into n from public.pryvate_checklist;
  if n <> 0 then raise exception 'AAL1 with a verified factor could read checklist'; end if;
  update public.pryvate_checklist set broker = 'Changed' where id = 'e0956e33-725f-4e84-9cf7-d7759a42e1e5';
  get diagnostics n = row_count;
  if n <> 0 then raise exception 'AAL1 with a verified factor could update checklist'; end if;
  delete from public.pryvate_checklist where id = 'e0956e33-725f-4e84-9cf7-d7759a42e1e5';
  get diagnostics n = row_count;
  if n <> 0 then raise exception 'AAL1 with a verified factor could delete checklist'; end if;
  begin
    insert into public.pryvate_checklist (broker, optout_url) values ('Forbidden', 'https://example.invalid');
  exception when insufficient_privilege then denied := true;
  end;
  if not denied then raise exception 'AAL1 with a verified factor could insert checklist'; end if;
end $$;

select set_config('request.jwt.claims', '{"sub":"e0956e33-725f-4e84-9cf7-d7759a42e1e1","role":"authenticated","aal":"aal2"}', true);
do $$
declare n integer;
begin
  if not public.pryvate_mfa_authorized() then raise exception 'Verified AAL2 was denied'; end if;
  select count(*) into n from public.pryvate_checklist;
  if n <> 1 then raise exception 'AAL2 did not retain account isolation'; end if;
end $$;

select set_config('request.jwt.claims', '{"sub":"e0956e33-725f-4e84-9cf7-d7759a42e1e2","role":"authenticated","aal":"aal1"}', true);
do $$
declare n integer;
begin
  if not public.pryvate_mfa_authorized() then raise exception 'Unverified factor blocked AAL1'; end if;
  select count(*) into n from public.pryvate_checklist;
  if n <> 1 then raise exception 'AAL1 without an enrolled factor did not retain account isolation'; end if;
end $$;
reset role;
set local role anon;
do $$
declare denied boolean := false;
begin
  begin
    perform public.pryvate_mfa_authorized();
  exception when insufficient_privilege then denied := true;
  end;
  if not denied then raise exception 'Anonymous role could execute MFA check'; end if;
end $$;
reset role;
