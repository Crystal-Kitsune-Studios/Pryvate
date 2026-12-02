"""Restricted, TLS-verified Supabase database connection settings for monitoring."""

from urllib.parse import unquote, urlsplit


def connection_options(uri, project_url):
    try:
        project = urlsplit(project_url)
        project_ref = project.hostname.split('.')[0]
        parsed = urlsplit(uri)
        host = parsed.hostname
        port = parsed.port or 5432
        username = unquote(parsed.username or '')
        password = unquote(parsed.password or '')
        database = unquote(parsed.path.lstrip('/'))
    except (ValueError, AttributeError):
        raise ValueError('Invalid monitoring database configuration.') from None
    direct = host == f'db.{project_ref}.supabase.co' and username == 'pryvate_monitor_login'
    pooler = (isinstance(host, str) and host.endswith('.pooler.supabase.com')
              and username == f'pryvate_monitor_login.{project_ref}')
    if (project.scheme != 'https' or project.hostname != f'{project_ref}.supabase.co'
            or parsed.scheme not in ('postgres', 'postgresql') or not (direct or pooler)
            or port not in (5432, 6543) or database != 'postgres'
            or parsed.query or parsed.fragment or not password or len(password) > 1024
            or any(ord(char) < 32 or ord(char) == 127 for char in password)):
        raise ValueError('Invalid monitoring database configuration.')
    return {'host': host, 'port': port, 'dbname': database, 'user': username, 'password': password,
            'sslmode': 'verify-full', 'connect_timeout': 5}
