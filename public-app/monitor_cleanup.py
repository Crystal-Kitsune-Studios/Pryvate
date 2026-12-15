"""Remove local mailbox state for accounts confirmed deleted by the ownership database."""

import logging
import sqlite3

from followup_monitor import OwnershipUnavailable


class AccountCleanup:
    def __init__(self, mail, followups, ownership, logger=None):
        self.mail, self.followups, self.ownership = mail, followups, ownership
        self.log = logger or logging.getLogger(__name__)
        self.cursor = ''

    def run_once(self):
        users = sorted(set(self.mail.vault.users_after(self.cursor))
                       | set(self.followups.users_after(self.cursor)))[:100]
        if not users:
            self.cursor = ''
            return {'unavailable': 0}
        unavailable = 0
        for user in users:
            self.cursor = user
            try:
                with self.mail.locked_user(user):
                    with self.ownership.account(user) as exists:
                        if exists is False:
                            self.followups.delete_for_user(user)
                            self.mail.vault.delete_user(user)
                        elif exists is not True:
                            raise OwnershipUnavailable('Account status could not be verified.')
            except (OwnershipUnavailable, sqlite3.Error, OSError, ValueError):
                unavailable += 1
                self.log.warning('An account cleanup check failed; stored data was retained.')
        return {'unavailable': unavailable}
