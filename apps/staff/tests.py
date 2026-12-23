from datetime import time, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from .clock import distance_m
from .models import StaffProfile, StaffShift

User = get_user_model()
PW = 'Sup3r-Secret-pw!'
GYM = {'lat': 24.7136, 'lng': 46.6753}
URL = '/api/staff/clock/'


class ClockTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='a', email='a@t.local', password=PW, role='admin')
        self.desk = User.objects.create_user(username='d', email='d@t.local', password=PW, role='receptionist')
        StaffProfile.objects.create(user=self.desk, department='front_desk')
        self.client.force_authenticate(self.desk)

    def set_location(self, radius=150):
        self.client.force_authenticate(self.admin)
        r = self.client.put(URL + 'location/', {**GYM, 'radius_m': radius}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.client.force_authenticate(self.desk)

    def test_clock_in_and_out(self):
        r = self.client.post(URL, {'action': 'in'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(r.data['on_shift'])
        self.assertEqual(self.client.post(URL, {'action': 'in'}, format='json').status_code, 400)   # already in
        StaffShift.objects.update(clock_in=timezone.now() - timedelta(hours=3))
        r = self.client.post(URL, {'action': 'out'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data['on_shift'])
        shift = StaffShift.objects.get()
        self.assertAlmostEqual(shift.minutes, 180, delta=1)
        self.assertEqual(self.client.post(URL, {'action': 'out'}, format='json').status_code, 400)    # not in
        self.assertAlmostEqual(self.client.get(URL).data['month_minutes'], 180, delta=1)

    def test_must_be_at_the_gym_once_a_location_is_set(self):
        self.set_location()
        r = self.client.post(URL, {'action': 'in'}, format='json')
        self.assertEqual(r.data['code'], 'location_needed')
        far = {'lat': GYM['lat'] + 0.01, 'lng': GYM['lng']}                           # ~1.1 km away
        r = self.client.post(URL, {'action': 'in', **far, 'accuracy': 20}, format='json')
        self.assertEqual((r.status_code, r.data['code']), (400, 'too_far'))
        near = {'lat': GYM['lat'] + 0.001, 'lng': GYM['lng']}                         # ~110 m
        r = self.client.post(URL, {'action': 'in', **near, 'accuracy': 15}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertAlmostEqual(StaffShift.objects.get().in_distance_m, 111, delta=3)

    def test_forgotten_clock_out_is_closed_automatically(self):
        StaffShift.objects.create(user=self.desk, clock_in=timezone.now() - timedelta(hours=30))
        r = self.client.post(URL, {'action': 'in'}, format='json')
        self.assertEqual(r.status_code, 201)
        old = StaffShift.objects.order_by('clock_in').first()
        self.assertTrue(old.auto_closed)
        self.assertEqual(old.minutes, 12 * 60)

    def test_late_against_shift_start(self):
        StaffProfile.objects.filter(user=self.desk).update(shift_start=time(9, 0), shift_end=time(17, 0))
        local = timezone.localtime().replace(hour=9, minute=40, second=0, microsecond=0)
        with mock.patch('apps.staff.clock.timezone.now', return_value=local):
            self.client.post(URL, {'action': 'in'}, format='json')
        self.assertEqual(StaffShift.objects.get().late_minutes, 40)

    def test_members_and_the_owner_dont_clock(self):
        member = User.objects.create_user(username='m', email='m@t.local', password=PW)
        self.client.force_authenticate(member)
        self.assertEqual(self.client.post(URL, {'action': 'in'}, format='json').status_code, 403)
        self.client.force_authenticate(self.desk)
        self.assertEqual(self.client.put(URL + 'location/', GYM, format='json').status_code, 403)

    def test_location_validation_and_clear(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.put(URL + 'location/', {'lat': 200, 'lng': 0}, format='json').status_code, 400)
        self.assertEqual(self.client.put(URL + 'location/', {**GYM, 'radius_m': 5}, format='json').status_code, 400)
        self.set_location()
        self.client.force_authenticate(self.admin)
        r = self.client.put(URL + 'location/', {'clear': True}, format='json')
        self.assertFalse(r.data['set'])

    def test_distance(self):
        self.assertAlmostEqual(distance_m(24.7136, 46.6753, 24.7236, 46.6753), 1112, delta=5)
