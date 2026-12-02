"""Bounded processing of explicitly authorized shared-mailbox follow-ups."""

import logging
import sqlite3
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag

from followup_monitor import OwnershipUnavailable
from shared_inbox import SharedInboxError
from shared_requests import SharedRequestError


def check_conversation(find_responses, verify_acknowledgment, broker, message_id):
    """Unverified replies require review; an empty complete search permits follow-up."""
    messages = find_responses(message_id)
    if not isinstance(messages, list):
        raise SharedInboxError('Shared inbox search returned an invalid result.')
    if not messages:
        return 'none'
    if verify_acknowledgment is None:
        return 'review'
    return ('verified_acknowledgment' if all(verify_acknowledgment(broker, message) is True
                                             for message in messages) else 'review')


class SharedWorker:
    def __init__(self, requests, allowed_users, guard, check, send, *, clock=None, logger=None):
        if not allowed_users or not all(callable(value) for value in (guard, check, send)):
            raise ValueError('A test allowlist and shared-mailbox safeguards are required.')
        self.requests = requests
        self.allowed_users = frozenset(allowed_users)
        self.guard, self.check, self.send = guard, check, send
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.log = logger or logging.getLogger(__name__)
        self.cursor = ''

    def run_once(self):
        now = self.clock()
        rows = self.requests.waiting_after(self.cursor)
        if not rows:
            self.cursor = ''
            return {'checked': 0, 'sent': 0, 'unavailable': 0}
        result = {'checked': 0, 'sent': 0, 'unavailable': 0}
        for row in rows:
            self.cursor = row['id']
            try:
                if row['user_id'] not in self.allowed_users:
                    raise SharedRequestError('Account is not enabled for mailbox testing.')
                sent = self.requests.send_followup(row['user_id'], row['id'], guard=self.guard,
                                                   check=self.check, send=self.send, now=now)
                result['checked'] += 1
                result['sent'] += int(sent)
            except (SharedRequestError, SharedInboxError, OwnershipUnavailable, sqlite3.Error,
                    InvalidTag, OSError, ValueError):
                result['unavailable'] += 1
                self.log.warning('A shared-mailbox follow-up could not be processed; details omitted.')
        return result


class SharedAccountCleanup:
    def __init__(self, requests, ownership, logger=None):
        self.requests, self.ownership = requests, ownership
        self.log = logger or logging.getLogger(__name__)
        self.cursor = ''

    def run_once(self):
        users = self.requests.users_after(self.cursor)
        if not users:
            self.cursor = ''
            return {'unavailable': 0}
        unavailable = 0
        for user in users:
            self.cursor = user
            try:
                with self.requests.lock:
                    with self.ownership.account(user) as exists:
                        if exists is False:
                            self.requests.delete_for_user(user)
                        elif exists is not True:
                            raise OwnershipUnavailable('Account status could not be verified.')
            except (OwnershipUnavailable, sqlite3.Error, OSError, ValueError):
                unavailable += 1
                self.log.warning('A shared-mailbox account cleanup failed; stored data was retained.')
        return {'unavailable': unavailable}


class SharedListingWorker:
    def __init__(self, requests, allowed_users, guard, check, *, clock=None, logger=None):
        if not allowed_users or not callable(guard) or not callable(check):
            raise ValueError('A test allowlist and listing safeguards are required.')
        self.requests, self.allowed_users, self.guard, self.check = requests, frozenset(allowed_users), guard, check
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.log = logger or logging.getLogger(__name__)
        self.cursor = ''

    def run_once(self):
        now = self.clock()
        rows = self.requests.listings_due_after(self.cursor, now)
        if not rows:
            self.cursor = ''
            return {'checked': 0, 'unavailable': 0}
        result = {'checked': 0, 'unavailable': 0}
        for row in rows:
            self.cursor = row['id']
            try:
                if row['user_id'] not in self.allowed_users:
                    raise SharedRequestError('Account is not enabled for mailbox testing.')
                result['checked'] += int(self.requests.check_listing(row['user_id'], row['id'],
                                         guard=self.guard, check=self.check, now=now))
            except (SharedRequestError, OwnershipUnavailable, sqlite3.Error, InvalidTag, OSError, ValueError):
                result['unavailable'] += 1
                self.log.warning('A listing check could not be processed; details omitted.')
        return result
