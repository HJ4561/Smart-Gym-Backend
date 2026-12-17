"""
Phone push for notifications, through Expo's push service (the Smart Gym app registers its token at
POST /api/notifications/devices/). Every notification made by service.notify() is also pushed to the
recipient's phones once the database transaction commits, in their language, unless they turned push
off. Pushing never raises and never blocks for long: the notification in the bell is what counts.

Settings: EXPO_PUSH_ENABLED (default on), EXPO_ACCESS_TOKEN (only if "enhanced push security" is turned
on for the Expo project).
"""
import json
import logging
import threading
import urllib.request
from contextlib import contextmanager

from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)

EXPO_URL = 'https://exp.host/--/api/v2/push/send'
CHUNK = 100          # Expo takes up to 100 messages a request
TIMEOUT = 4          # seconds

_local = threading.local()


def enabled():
    return getattr(settings, 'EXPO_PUSH_ENABLED', True)


def _message(n, token):
    ar = getattr(n.recipient, 'language', 'en') == 'ar'
    title = (n.title_ar if ar and n.title_ar else n.title) or 'Smart Gym'
    body = (n.message_ar if ar and n.message_ar else n.message) or ''
    return {
        'to': token,
        'title': title[:180],
        'body': body[:500],
        'sound': 'default',
        'channelId': 'default',
        'priority': 'high' if n.priority == 'high' else 'default',
        'data': {'notification_id': n.id, 'path': n.action_path or '', 'category': n.category},
    }


def _post(messages):
    """Send one batch to Expo; returns its tickets (one per message, same order)."""
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    token = getattr(settings, 'EXPO_ACCESS_TOKEN', '')
    if token:
        headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(EXPO_URL, data=json.dumps(messages).encode(), headers=headers, method='POST')
    with urllib.request.urlopen(req, timeout=TIMEOUT) as res:   # noqa: S310 (fixed https URL)
        return json.loads(res.read().decode() or '{}').get('data') or []


def send(notifications):
    """Push these notifications to their recipients' phones. Never raises."""
    from .models import NotificationPreference, PushDevice
    try:
        if not enabled() or not notifications:
            return
        users = {n.recipient_id for n in notifications}
        off = set(NotificationPreference.objects.filter(user_id__in=users, push_enabled=False)
                  .values_list('user_id', flat=True))
        tokens = {}
        for d in PushDevice.objects.filter(user_id__in=users - off):
            tokens.setdefault(d.user_id, []).append(d.token)
        messages = [_message(n, t) for n in notifications for t in tokens.get(n.recipient_id, [])]
        gone = []
        for i in range(0, len(messages), CHUNK):
            batch = messages[i:i + CHUNK]
            try:
                tickets = _post(batch)
            except Exception:   # noqa: BLE001 — network trouble: the bell still has it
                logger.warning('Expo push failed for %d message(s)', len(batch), exc_info=True)
                continue
            for msg, ticket in zip(batch, tickets):
                if ticket.get('status') == 'error':
                    if (ticket.get('details') or {}).get('error') == 'DeviceNotRegistered':
                        gone.append(msg['to'])   # app uninstalled or notifications reset
                    else:
                        logger.warning('Expo push error: %s', ticket.get('message'))
        if gone:
            PushDevice.objects.filter(token__in=gone).delete()
    except Exception:   # noqa: BLE001
        logger.exception('Push sending failed')


def queue(notification):
    """Push once the current transaction commits (at once outside one); inside batch(), with the batch.
    Nothing is kept between transactions: a rolled-back one simply drops its pushes."""
    if not enabled():
        return
    stack = getattr(_local, 'batches', None)
    if stack:
        stack[-1].append(notification)
    else:
        transaction.on_commit(lambda: send([notification]))


@contextmanager
def batch():
    """Collect the pushes made inside (e.g. one per admin) and send them in one request."""
    if not hasattr(_local, 'batches'):
        _local.batches = []
    _local.batches.append([])
    try:
        yield
    finally:
        items = _local.batches.pop()
        if items:
            if _local.batches:
                _local.batches[-1].extend(items)
            else:
                transaction.on_commit(lambda: send(items))
