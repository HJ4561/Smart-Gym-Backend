from unittest import mock

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from . import push
from .models import NotificationPreference, PushDevice
from apps.core.i18n import bi

from .service import notify, notify_staff

User = get_user_model()
PW = 'Sup3r-Secret-pw!'
TOKEN = 'ExponentPushToken[abc123]'


class Base(APITestCase):
    def setUp(self):
        self.member = User.objects.create_user(username='m', email='m@t.local', password=PW, role='member')
        self.other = User.objects.create_user(username='o', email='o@t.local', password=PW, role='member')


class DeviceEndpointTests(Base):
    url = '/api/notifications/devices/'

    def test_register_and_unregister(self):
        self.client.force_authenticate(self.member)
        r = self.client.post(self.url, {'token': TOKEN, 'platform': 'android'}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(PushDevice.objects.get().user, self.member)
        self.client.post(self.url, {'token': TOKEN, 'platform': 'android'}, format='json')
        self.assertEqual(PushDevice.objects.count(), 1)   # registering again doesn't duplicate
        r = self.client.delete(self.url, {'token': TOKEN}, format='json')
        self.assertEqual(r.status_code, 204)
        self.assertFalse(PushDevice.objects.exists())

    def test_phone_moves_to_the_account_that_signs_in(self):
        PushDevice.objects.create(user=self.other, token=TOKEN)
        self.client.force_authenticate(self.member)
        self.client.post(self.url, {'token': TOKEN}, format='json')
        self.assertEqual(PushDevice.objects.get(token=TOKEN).user, self.member)

    def test_cannot_remove_someone_elses_device(self):
        PushDevice.objects.create(user=self.other, token=TOKEN)
        self.client.force_authenticate(self.member)
        self.client.delete(self.url, {'token': TOKEN}, format='json')
        self.assertTrue(PushDevice.objects.filter(token=TOKEN).exists())

    def test_rejects_bad_token_and_anonymous(self):
        r = self.client.post(self.url, {'token': TOKEN}, format='json')
        self.assertIn(r.status_code, (401, 403))
        self.client.force_authenticate(self.member)
        r = self.client.post(self.url, {'token': 'not-a-token'}, format='json')
        self.assertEqual(r.status_code, 400)


@mock.patch('apps.notifications.push._post')
class SendTests(Base):
    def test_notify_pushes_after_commit_in_users_language(self, post):
        post.return_value = [{'status': 'ok'}]
        PushDevice.objects.create(user=self.member, token=TOKEN)
        self.member.language = 'ar'
        self.member.save(update_fields=['language'])
        with self.captureOnCommitCallbacks(execute=True):
            n = notify(self.member, 'payment', bi('Order paid', 'تم دفع الطلب'), bi('Thanks', 'شكرا'),
                       action_path='/dashboard/shop', priority='high')
            post.assert_not_called()   # nothing leaves before the commit
        (messages,), _ = post.call_args
        self.assertEqual(messages, [{
            'to': TOKEN, 'title': 'تم دفع الطلب', 'body': 'شكرا', 'sound': 'default', 'channelId': 'default',
            'priority': 'high', 'data': {'notification_id': n.id, 'path': '/dashboard/shop', 'category': 'payment'},
        }])

    def test_no_devices_no_request(self, post):
        with self.captureOnCommitCallbacks(execute=True):
            notify(self.member, 'system', 'Hi', 'There')
        post.assert_not_called()

    def test_push_turned_off_is_respected(self, post):
        PushDevice.objects.create(user=self.member, token=TOKEN)
        NotificationPreference.objects.create(user=self.member, push_enabled=False)
        with self.captureOnCommitCallbacks(execute=True):
            notify(self.member, 'system', 'Hi', 'There')
        post.assert_not_called()

    def test_uninstalled_app_token_is_removed(self, post):
        post.return_value = [{'status': 'error', 'message': 'gone', 'details': {'error': 'DeviceNotRegistered'}}]
        PushDevice.objects.create(user=self.member, token=TOKEN)
        with self.captureOnCommitCallbacks(execute=True):
            notify(self.member, 'system', 'Hi', 'There')
        self.assertFalse(PushDevice.objects.exists())

    def test_network_failure_never_breaks_the_action(self, post):
        post.side_effect = OSError('offline')
        PushDevice.objects.create(user=self.member, token=TOKEN)
        with self.captureOnCommitCallbacks(execute=True):
            n = notify(self.member, 'system', 'Hi', 'There')
        self.assertIsNotNone(n)
        self.assertTrue(PushDevice.objects.exists())

    def test_staff_notifications_go_in_one_request(self, post):
        post.return_value = [{'status': 'ok'}] * 2
        a1 = User.objects.create_user(username='a1', email='a1@t.local', password=PW, role='admin')
        a2 = User.objects.create_user(username='a2', email='a2@t.local', password=PW, role='manager')
        PushDevice.objects.create(user=a1, token='ExponentPushToken[a1]')
        PushDevice.objects.create(user=a2, token='ExponentPushToken[a2]')
        with self.captureOnCommitCallbacks(execute=True):
            notify_staff('system', 'New signup', 'Check it')
        self.assertEqual(post.call_count, 1)
        self.assertEqual({m['to'] for m in post.call_args[0][0]}, {'ExponentPushToken[a1]', 'ExponentPushToken[a2]'})

    @override_settings(EXPO_PUSH_ENABLED=False)
    def test_can_be_switched_off(self, post):
        PushDevice.objects.create(user=self.member, token=TOKEN)
        with self.captureOnCommitCallbacks(execute=True):
            notify(self.member, 'system', 'Hi', 'There')
        post.assert_not_called()

    def test_rolled_back_transaction_does_not_block_later_pushes(self, post):
        from django.db import transaction
        post.return_value = [{'status': 'ok'}]
        PushDevice.objects.create(user=self.member, token=TOKEN)
        try:
            with transaction.atomic():
                notify(self.member, 'system', 'Lost', 'x')
                raise RuntimeError
        except RuntimeError:
            pass
        with self.captureOnCommitCallbacks(execute=True):
            notify(self.member, 'system', 'Kept', 'y')
        self.assertEqual([m['title'] for m in post.call_args[0][0]], ['Kept'])
        self.assertIsNotNone(push)
