"""Conservative reply detection for a user-selected sent conversation.

Not yet connected to a worker. Incomplete provider data raises an error rather
than reporting that no reply was received.
"""

from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from mail_oauth import OAuthError
from mail_reader import _id, _request


def _date(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        raise OAuthError('Mailbox provider returned an invalid message date.') from None


def has_later_message(oauth, access, conversation_id, sent_message_id):
    conversation_id, sent_message_id = _id(conversation_id), _id(sent_message_id)
    if oauth.provider == 'google':
        query = urlencode({'format': 'metadata'})
        url = ('https://gmail.googleapis.com/gmail/v1/users/me/threads/'
               + quote(conversation_id, safe='') + '?' + query)
        thread = _request(oauth, url, access)
        messages = thread.get('messages')
        if (thread.get('id') != conversation_id or not isinstance(messages, list)
                or not messages or len(messages) > 100):
            raise OAuthError('Mailbox conversation is unavailable or too large to check safely.')
        observed = []
        for item in messages:
            if not isinstance(item, dict):
                raise OAuthError('Mailbox provider returned invalid conversation data.')
            try:
                date = int(item['internalDate'])
                if date < 0:
                    raise ValueError()
            except (KeyError, ValueError, TypeError):
                raise OAuthError('Mailbox provider returned an invalid message date.') from None
            observed.append((_id(item.get('id')), date))
    elif oauth.provider == 'microsoft':
        escaped = conversation_id.replace("'", "''")
        query = urlencode({'$filter': "conversationId eq '" + escaped + "'",
                           '$select': 'id,conversationId,receivedDateTime', '$top': 100})
        page = _request(oauth, 'https://graph.microsoft.com/v1.0/me/messages?' + query, access)
        messages = page.get('value')
        if (not isinstance(messages, list) or not messages or len(messages) > 100
                or page.get('@odata.nextLink')):
            raise OAuthError('Mailbox conversation is unavailable or too large to check safely.')
        observed = []
        for item in messages:
            if not isinstance(item, dict) or item.get('conversationId') != conversation_id:
                raise OAuthError('Mailbox provider returned invalid conversation data.')
            observed.append((_id(item.get('id')), _date(item.get('receivedDateTime'))))
    else:
        raise OAuthError('Unsupported mailbox provider.')
    anchors = [date for message_id, date in observed if message_id == sent_message_id]
    if len(anchors) != 1 or len({message_id for message_id, _ in observed}) != len(observed):
        raise OAuthError('The selected sent message is no longer available.')
    anchor = anchors[0]
    return any(message_id != sent_message_id and date >= anchor for message_id, date in observed)
