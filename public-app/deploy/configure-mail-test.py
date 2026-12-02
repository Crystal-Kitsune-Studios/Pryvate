#!/usr/bin/env python3
"""Create private, test-only mail configuration without exposing client secrets."""

import getpass
import os
import re
import sqlite3
import stat
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from followups import FollowUps


def write_config(home, user_id, providers):
    home = Path(home)
    if any(char.isspace() for char in str(home)):
        raise ValueError('The home path must not contain whitespace.')
    try:
        if str(uuid.UUID(user_id)) != user_id:
            raise ValueError()
    except (TypeError, ValueError, AttributeError):
        raise ValueError('Use the canonical UUID of a confirmed Pryvate test account.') from None
    if not providers or set(providers) - {'google', 'microsoft'}:
        raise ValueError('Choose Google, Microsoft, or both.')
    config_dir = home / '.config' / 'pryvate'
    state_dir = home / '.local' / 'state' / 'pryvate'
    for path in (config_dir, state_dir):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Pryvate configuration and state directories must be private and owned by this user.')
    files = {config_dir / 'mail-test.key': os.urandom(32)}
    followup_path = state_dir / 'mail-test-followups.sqlite'
    settings = [
        f'PRYVATE_MAIL_DB={state_dir / "mail-test.sqlite"}',
        f'PRYVATE_MAIL_KEY_FILE={config_dir / "mail-test.key"}',
        f'PRYVATE_MAIL_TEST_USERS={user_id}',
        f'PRYVATE_FOLLOWUP_DB={followup_path}',
    ]
    for provider, pair in providers.items():
        client_id, secret = pair
        if (not isinstance(client_id, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,256}', client_id)
                or not isinstance(secret, str) or not secret or len(secret) > 4096
                or any(ord(char) < 32 or ord(char) == 127 for char in secret)):
            raise ValueError('Invalid OAuth client ID or secret.')
        secret_path = config_dir / f'mail-test-{provider}.secret'
        files[secret_path] = secret.encode('utf-8')
        prefix = 'PRYVATE_MAIL_' + provider.upper()
        settings.extend((f'{prefix}_CLIENT_ID={client_id}', f'{prefix}_CLIENT_SECRET_FILE={secret_path}'))
    files[followup_path] = b''
    files[config_dir / 'mail-test.env'] = ('\n'.join(settings) + '\n').encode()
    if os.path.lexists(state_dir / 'mail-test.sqlite'):
        raise FileExistsError('A test mailbox database already exists; no files were changed.')
    created = []
    try:
        for path, data in files.items():
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            created.append(path)
            with os.fdopen(fd, 'wb') as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
        FollowUps(followup_path)
    except (OSError, ValueError, sqlite3.Error, KeyboardInterrupt):
        for path in created:
            path.unlink()
        raise


def main():
    if not sys.stdin.isatty():
        raise SystemExit('Run this interactively in a private terminal.')
    user_id = input('Confirmed Pryvate test account UUID: ').strip()
    selection = input('Providers to configure (google, microsoft, or both): ').strip().lower()
    selected = {'google': ('google',), 'microsoft': ('microsoft',), 'both': ('google', 'microsoft')}
    if selection not in selected:
        raise SystemExit('Choose google, microsoft, or both.')
    providers = {}
    for provider in selected[selection]:
        client_id = input(f'{provider} client ID: ').strip()
        secret = getpass.getpass(f'{provider} client secret (hidden): ')
        providers[provider] = (client_id, secret)
    write_config(Path.home(), user_id, providers)
    print('Private test configuration created. It is not enabled; do not share these files.')


if __name__ == '__main__':
    main()
