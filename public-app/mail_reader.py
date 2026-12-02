"""Read a bounded list of sent-message metadata from an authorized mailbox."""

import re
from datetime import datetime, timezone
from email.utils import getaddresses
from urllib.parse import quote, urlencode
from urllib.request import Request

from mail_oauth import OAuthError


def _text(value, limit):
    if not isinstance(value, str):
        return ''
    return re.sub(r'[\x00-\x1f\x7f]', ' ', value)[:limit]


def _id(value):
    if not isinstance(value, str) or not value or len(value) > 1024 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise OAuthError('Mailbox provider returned invalid message identifiers.')
    return value


def _request(oauth, url, access):
    return oauth._json(Request(url, headers={'Accept': 'application/json', 'Authorization': 'Bearer ' + access}))


def recent_sent(oauth, access):
    if oauth.provider == 'google':
        base = 'https://gmail.googleapis.com/gmail/v1/users/me/messages'
        page = _request(oauth, base + '?' + urlencode({'q': 'in:sent', 'maxResults': 10}), access)
        messages = page.get('messages', [])
        if not isinstance(messages, list) or len(messages) > 10:
            raise OAuthError('Mailbox provider returned an invalid message list.')
        result = []
        for item in messages:
            if not isinstance(item, dict):
                raise OAuthError('Mailbox provider returned an invalid message.')
            message_id = _id(item.get('id'))
            query = urlencode([('format', 'metadata'), ('metadataHeaders', 'Subject'), ('metadataHeaders', 'To')])
            message = _request(oauth, base + '/' + quote(message_id, safe='') + '?' + query, access)
            labels, payload = message.get('labelIds'), message.get('payload')
            if (message.get('id') != message_id or not isinstance(labels, list) or 'SENT' not in labels
                    or not isinstance(payload, dict)):
                raise OAuthError('Mailbox provider returned an invalid sent message.')
            headers = payload.get('headers', [])
            if not isinstance(headers, list):
                raise OAuthError('Mailbox provider returned invalid message metadata.')
            fields = {}
            for header in headers:
                if isinstance(header, dict) and isinstance(header.get('name'), str):
                    name = header['name'].lower()
                    if name in ('subject', 'to') and name not in fields:
                        fields[name] = header.get('value')
            try:
                sent_at = datetime.fromtimestamp(int(message['internalDate']) / 1000, tz=timezone.utc).isoformat()
            except (KeyError, ValueError, TypeError, OverflowError, OSError):
                raise OAuthError('Mailbox provider returned an invalid sent date.') from None
            recipients = [_text(address, 254) for _, address in getaddresses([_text(fields.get('to'), 2000)]) if address]
            result.append({'id': message_id, 'conversation_id': _id(message.get('threadId')),
                           'subject': _text(fields.get('subject'), 200), 'recipients': recipients[:10], 'sent_at': sent_at})
        return result
    if oauth.provider == 'microsoft':
        query = urlencode({'$select': 'id,conversationId,subject,toRecipients,sentDateTime',
                           '$orderby': 'sentDateTime desc', '$top': 10})
        page = _request(oauth, 'https://graph.microsoft.com/v1.0/me/mailFolders/sentitems/messages?' + query, access)
        messages = page.get('value')
        if not isinstance(messages, list) or len(messages) > 10:
            raise OAuthError('Mailbox provider returned an invalid message list.')
        result = []
        for message in messages:
            if not isinstance(message, dict) or not isinstance(message.get('toRecipients'), list):
                raise OAuthError('Mailbox provider returned invalid message metadata.')
            try:
                sent = datetime.fromisoformat(message['sentDateTime'].replace('Z', '+00:00'))
                if sent.tzinfo is None:
                    raise ValueError()
            except (KeyError, ValueError, TypeError, AttributeError):
                raise OAuthError('Mailbox provider returned an invalid sent date.') from None
            recipients = []
            for recipient in message['toRecipients'][:10]:
                if not isinstance(recipient, dict) or not isinstance(recipient.get('emailAddress'), dict):
                    raise OAuthError('Mailbox provider returned invalid recipients.')
                recipients.append(_text(recipient['emailAddress'].get('address'), 254))
            result.append({'id': _id(message.get('id')), 'conversation_id': _id(message.get('conversationId')),
                           'subject': _text(message.get('subject'), 200), 'recipients': recipients,
                           'sent_at': sent.astimezone(timezone.utc).isoformat()})
        return result
    raise OAuthError('Unsupported mailbox provider.')
