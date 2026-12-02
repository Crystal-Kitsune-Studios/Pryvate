#!/usr/bin/env python3
"""Provision a private restricted monitoring password; never persist the administrator password."""

import getpass
import os
import re
import secrets
import stat
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitor_database import connection_options


def configure(project_ref, pooler_host, admin_password, config_dir, connect, sql):
    if not re.fullmatch(r'[a-z0-9]{1,63}', project_ref):
        raise ValueError('Invalid project reference.')
    if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.pooler\.supabase\.com', pooler_host):
        raise ValueError('Invalid Supabase pooler host.')
    config_dir = Path(config_dir)
    info = config_dir.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Pryvate configuration directory must be private and owned by this user.')
    path = config_dir / 'monitor-test.dsn'
    if os.path.lexists(path):
        raise FileExistsError('Monitor configuration already exists; no files were changed.')

    password = secrets.token_urlsafe(32)
    project = f'https://{project_ref}.supabase.co'
    uri = (f'postgresql://pryvate_monitor_login.{project_ref}:{quote(password, safe="")}'
           f'@{pooler_host}:5432/postgres')
    options = connection_options(uri, project)
    admin_options = dict(options, user=f'postgres.{project_ref}', password=admin_password)
    with connect(**admin_options) as admin:
        with admin.cursor() as cursor:
            cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pryvate_monitor_login'), "
                           "to_regprocedure('pryvate_monitor.owns_followup(uuid,uuid)') IS NOT NULL, "
                           "to_regprocedure('pryvate_monitor.account_exists(uuid)') IS NOT NULL")
            if cursor.fetchone() != (True, True, True):
                raise ValueError('The reviewed monitoring database migration is not installed.')
            cursor.execute(sql.SQL('ALTER ROLE pryvate_monitor_login PASSWORD {}').format(sql.Literal(password)))
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                file.write(uri + '\n')
                file.flush()
                os.fsync(file.fileno())

    with connect(**options) as restricted:
        with restricted.cursor() as cursor:
            cursor.execute("SELECT pryvate_monitor.account_exists(%s::uuid), "
                           "pryvate_monitor.owns_followup(%s::uuid, %s::uuid), "
                           "has_table_privilege(current_user, 'public.pryvate_checklist', 'SELECT'), "
                           "has_table_privilege(current_user, (SELECT c.oid FROM pg_catalog.pg_class c "
                           "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                           "WHERE n.nspname = 'auth' AND c.relname = 'users'), 'SELECT')",
                           ('00000000-0000-0000-0000-000000000000',) * 3)
            if cursor.fetchone() != (False, False, False, False):
                raise ValueError('Restricted monitor login did not pass isolation checks.')
    return path


def main():
    if not sys.stdin.isatty() or len(sys.argv) != 3:
        raise SystemExit('Run interactively with the project reference and Supabase pooler host.')
    import psycopg
    from psycopg import sql
    admin_password = getpass.getpass('Supabase database password (hidden; used once): ')
    try:
        configure(sys.argv[1], sys.argv[2], admin_password, Path.home() / '.config' / 'pryvate',
                  psycopg.connect, sql)
    except (psycopg.Error, OSError, ValueError):
        raise SystemExit('Monitor setup failed. If a monitor-test.dsn file exists, retain it for review; do not retry yet.') from None
    print('Restricted monitor configuration created and checked. Monitoring is not enabled.')


if __name__ == '__main__':
    main()
