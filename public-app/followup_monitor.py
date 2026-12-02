"""Fail-closed reply monitoring using an ownership guard held during mailbox access."""

import logging
import sqlite3

from cryptography.exceptions import InvalidTag

from mail_oauth import OAuthError


class OwnershipUnavailable(Exception):
    pass


class FollowUpMonitor:
    def __init__(self, followups, mail, ownership_guard, logger=None):
        if not callable(ownership_guard):
            raise ValueError('An account and checklist ownership guard is required.')
        self.followups, self.mail, self.ownership_guard = followups, mail, ownership_guard
        self.log = logger or logging.getLogger(__name__)
        self.cursor = ''

    def run_once(self):
        rows = self.followups.pending_after(self.cursor)
        if not rows:
            self.cursor = ''
            return {'checked': 0, 'replied': 0, 'unavailable': 0}
        result = {'checked': 0, 'replied': 0, 'unavailable': 0}
        for row in rows:
            self.cursor = row['id']
            try:
                if row['user_id'] not in self.mail.allowed_users:
                    raise OwnershipUnavailable('Account is not enabled for mailbox testing.')
                with self.mail.locked_mailbox(row['user_id'], row['mailbox_id']):
                    with self.followups.lock:
                        current = self.followups.get(row['user_id'], row['id'])
                        if not current or current['state'] != 'pending' or not current['monitor_enabled']:
                            continue
                        with self.ownership_guard(row['user_id'], row['checklist_id']) as owned:
                            if owned is not True:
                                raise OwnershipUnavailable('Account or checklist ownership could not be verified.')
                            later = self.mail.check_conversation(row['user_id'], row['mailbox_id'],
                                                                 row['conversation_id'], row['sent_message_id'])
                            result['checked'] += 1
                            if later and self.followups.stop(row['user_id'], row['id'], replied=True):
                                result['replied'] += 1
            except (OwnershipUnavailable, OAuthError, InvalidTag, sqlite3.Error, OSError, ValueError):
                result['unavailable'] += 1
                self.log.warning('A follow-up could not be checked; it remains pending.')
        return result
