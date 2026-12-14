"""Opt-in OAuth mailbox connections for the public API."""

import os
import stat
import threading
import uuid
from contextlib import ExitStack, contextmanager

from cryptography.exceptions import InvalidTag

from mail_oauth import MailOAuth, OAuthError
from mail_monitor import has_later_message
from mail_reader import recent_sent
from mail_vault import MailVault


def _secret_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError('Mail secret files must be private regular files.')
        with os.fdopen(fd, 'rb', closefd=False) as file:
            data = file.read(16385)
        if not data or len(data) > 16384:
            raise ValueError('Invalid mail secret file.')
        return data
    finally:
        os.close(fd)


class MailConnections:
    def __init__(self, vault, clients, allowed_users):
        self.vault = vault
        self.clients = clients
        if not allowed_users:
            raise ValueError('At least one mailbox test account is required.')
        self.allowed_users = frozenset(allowed_users)
        try:
            if any(str(uuid.UUID(user)) != user for user in self.allowed_users):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ValueError('Mailbox test account IDs must be canonical UUIDs.') from None
        self.locks = [threading.RLock() for _ in range(64)]

    def _lock(self, user, provider):
        return self.locks[hash((user, provider)) % len(self.locks)]

    @contextmanager
    def locked_user(self, user):
        with ExitStack() as stack:
            indices = sorted({hash((user, provider)) % len(self.locks) for provider in ('google', 'microsoft')})
            for index in indices:
                stack.enter_context(self.locks[index])
            yield

    @classmethod
    def from_environment(cls, origin):
        path = os.environ.get('PRYVATE_MAIL_DB')
        if not path:
            return None
        key_path = os.environ.get('PRYVATE_MAIL_KEY_FILE')
        if not key_path:
            raise ValueError('PRYVATE_MAIL_KEY_FILE is required when mail is enabled.')
        vault = MailVault(path, _secret_file(key_path))
        clients = {}
        for provider in ('google', 'microsoft'):
            prefix = 'PRYVATE_MAIL_' + provider.upper()
            client_id = os.environ.get(prefix + '_CLIENT_ID')
            secret_path = os.environ.get(prefix + '_CLIENT_SECRET_FILE')
            if bool(client_id) != bool(secret_path):
                raise ValueError('Both mail OAuth client ID and secret file are required.')
            if client_id:
                clients[provider] = MailOAuth(provider, client_id, _secret_file(secret_path).decode().strip(), origin)
        if not clients:
            raise ValueError('Configure at least one mailbox provider.')
        allowed_users = [value.strip() for value in os.environ.get('PRYVATE_MAIL_TEST_USERS', '').split(',') if value.strip()]
        return cls(vault, clients, allowed_users)

    def start(self, user, provider):
        if provider not in self.clients:
            raise ValueError('That mailbox provider is not available.')
        with self._lock(user, provider):
            state, challenge = self.vault.begin(user, provider)
        return {'url': self.clients[provider].authorization_url(state, challenge),
                'state': state, 'provider': provider}

    def finish(self, user, provider, state, code):
        if provider not in self.clients:
            raise ValueError('That mailbox provider is not available.')
        with self._lock(user, provider):
            auth = self.vault.consume(state, provider, user_id=user)
            if not auth:
                raise ValueError('Mailbox authorization expired or does not match your account.')
            credentials = self.clients[provider].exchange(code, auth['verifier'])
            if not self.vault.save(auth, credentials):
                raise ValueError('Mailbox authorization was cancelled. Start again.')

    def disconnect(self, user, provider):
        if provider not in self.clients:
            raise ValueError('That mailbox provider is not available.')
        with self._lock(user, provider):
            revoked = False
            try:
                if provider == 'google':
                    mailboxes = [item for item in self.vault.list(user) if item['provider'] == provider]
                    if mailboxes:
                        mailbox = self.vault.get(user, mailboxes[0]['id'])
                        if mailbox:
                            revoked = self.clients[provider].revoke(mailbox['credentials']['refresh_token'])
            except (OAuthError, InvalidTag):
                revoked = False
            finally:
                self.vault.disconnect(user, provider)
            return revoked

    def recent_sent(self, user, mailbox_id):
        return self._read(user, mailbox_id, lambda client, access: recent_sent(client, access))

    def check_conversation(self, user, mailbox_id, conversation_id, sent_message_id):
        return self._read(user, mailbox_id, lambda client, access:
                          has_later_message(client, access, conversation_id, sent_message_id))

    @contextmanager
    def locked_mailbox(self, user, mailbox_id):
        if not isinstance(mailbox_id, str) or len(mailbox_id) > 64:
            raise ValueError('Select a mailbox.')
        mailbox = self.vault.get(user, mailbox_id)
        if not mailbox or mailbox['provider'] not in self.clients:
            raise ValueError('Mailbox is not connected.')
        provider = mailbox['provider']
        with self._lock(user, provider):
            mailbox = self.vault.get(user, mailbox_id)
            if not mailbox or mailbox['provider'] != provider:
                raise ValueError('Mailbox is not connected.')
            yield mailbox

    def _read(self, user, mailbox_id, action):
        with self.locked_mailbox(user, mailbox_id) as mailbox:
            credentials = mailbox['credentials']
            client = self.clients[mailbox['provider']]
            access, rotated = client.refresh(credentials['refresh_token'])
            if not self.vault.rotate_refresh_token(user, mailbox_id, credentials['refresh_token'], rotated):
                raise OAuthError('Mailbox connection changed. Please try again.')
            return action(client, access)
