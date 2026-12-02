-- Apply only where the existing public.rls_auto_enable() event trigger function exists.
begin;
revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
commit;
