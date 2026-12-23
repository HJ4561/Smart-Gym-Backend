from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.core.sides import using_side
from apps.members.models import CheckIn, Membership, MembershipPlan
from apps.payments.models import Transaction

from . import forecast as fc

User = get_user_model()
PW = 'Sup3r-Secret-pw!'
FEMALE = 'https://smart-gym-female.vercel.app'
MALE = 'https://gym-member-and-admin.vercel.app'


class ForecastTests(SimpleTestCase):
    def test_seasonal_uses_last_years_pattern_and_yearly_growth(self):
        year1 = [10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30, 32]
        year2 = [v * 1.2 for v in year1]                          # 20% up on the year before
        method, pts = fc.forecast([0, 0] + year1 + year2, horizon=13)
        self.assertEqual(method, 'seasonal')
        # the current month is year2[0]'s month one year on
        self.assertAlmostEqual(pts[0][0], year2[0] * 1.2)            # 12 → 14.4
        self.assertAlmostEqual(sum(p[0] for p in pts[:12]), sum(year2) * 1.2)
        for value, low, high in pts:
            self.assertLessEqual(low, value)
            self.assertGreaterEqual(high, value)

    def test_a_ramp_up_year_is_not_taken_for_growth(self):
        ramp = [1, 2, 4, 8, 12, 16, 20, 22, 24, 25, 26, 27, 28, 29, 30, 30, 31, 31, 32]   # 19 months, filling up
        method, pts = fc.forecast(ramp, horizon=13)
        self.assertEqual(method, 'trend')
        self.assertLess(sum(p[0] for p in pts[1:13]), sum(ramp[-12:]) * 1.4)         # not "×2 next year"

    def test_growth_is_capped(self):
        method, pts = fc.forecast([1] * 12 + [50] * 12, horizon=1)
        self.assertEqual(method, 'seasonal')
        self.assertAlmostEqual(pts[0][0], 75.0)                 # ×1.5 at most

    def test_short_history_uses_a_damped_trend(self):
        method, pts = fc.forecast([10, 20, 30, 40], horizon=13)
        self.assertEqual(method, 'trend')
        self.assertGreater(pts[0][0], 40)
        steps = [b[0] - a[0] for a, b in zip(pts, pts[1:])]
        self.assertTrue(all(s2 < s1 for s1, s2 in zip(steps, steps[1:])))     # growth flattens out

    def test_never_negative_and_too_little_data(self):
        method, pts = fc.forecast([40, 30, 20, 10, 0], horizon=13)
        self.assertTrue(all(v >= 0 and lo >= 0 for v, lo, _ in pts))
        self.assertEqual(fc.forecast([0, 0, 5], horizon=2)[0], 'too_little')
        self.assertEqual(fc.forecast([], horizon=2)[1][0], (0.0, 0.0, 0.0))

    def test_total_range(self):
        value, low, high = fc.total([(10, 8, 12), (10, 8, 12)])
        self.assertEqual(value, 20)
        self.assertTrue(low < 20 < high)


class OwnerSignInTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='o', email='owner@t.local', password=PW, role='owner')
        self.male_admin = User.objects.create_user(username='ma', email='ma@t.local', password=PW, role='admin')

    def login(self, email, origin):
        return self.client.post('/api/auth/login/', {'email': email, 'password': PW}, format='json', HTTP_ORIGIN=origin)

    def test_owner_signs_in_on_both_gyms_sites_and_apps(self):
        for origin in (MALE, FEMALE):
            r = self.login('owner@t.local', origin)
            self.assertEqual(r.status_code, 200, r.data)
            token = r.data['access']
            me = self.client.get('/api/auth/me/', HTTP_ORIGIN=origin, HTTP_AUTHORIZATION=f'Bearer {token}')
            self.assertEqual(me.status_code, 200)
            self.assertEqual(me.data['role'], 'owner')
            refreshed = self.client.post('/api/auth/refresh/', {'refresh': r.data['refresh']}, format='json',
                                         HTTP_ORIGIN=origin)
            self.assertEqual(refreshed.status_code, 200, refreshed.data)
        r = self.client.post('/api/auth/login/', {'email': 'owner@t.local', 'password': PW}, format='json',
                             HTTP_X_GYM_SIDE='female')                       # the female app
        self.assertEqual(r.status_code, 200)

    def test_other_accounts_still_stay_on_their_own_gym(self):
        self.assertEqual(self.login('ma@t.local', FEMALE).status_code, 401)
        token = self.login('ma@t.local', MALE).data['access']
        r = self.client.get('/api/auth/me/', HTTP_ORIGIN=FEMALE, HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(r.status_code, 401)
        refresh = self.login('ma@t.local', MALE).data['refresh']
        r = self.client.post('/api/auth/refresh/', {'refresh': refresh}, format='json', HTTP_ORIGIN=FEMALE)
        self.assertEqual(r.status_code, 401)

    def test_wrong_owner_password_is_refused(self):
        r = self.client.post('/api/auth/login/', {'email': 'owner@t.local', 'password': 'nope-nope-1'},
                             format='json', HTTP_ORIGIN=FEMALE)
        self.assertEqual(r.status_code, 401)

    def test_only_the_owner_sees_the_dashboard(self):
        self.client.force_authenticate(self.male_admin)
        self.assertEqual(self.client.get('/api/owner/dashboard/').status_code, 403)


class DashboardTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='o', email='owner@t.local', password=PW, role='owner')
        today = timezone.localdate()
        now = timezone.now()
        self.plan_m = MembershipPlan.objects.create(name='pro', display_name='Pro', price_monthly=100, price_annual=1000)
        with using_side('female'):
            self.plan_f = MembershipPlan.objects.create(name='pro', display_name='Pro', price_monthly=120, price_annual=1200)

        def member(email, side, plan, start, expiry):
            with using_side(side):
                u = User.objects.create_user(username=email, email=email, password=PW, side=side)
                Membership.objects.create(member=u, plan=plan, start_date=start, expiry_date=expiry,
                                          status='active' if expiry > today else 'expired')
            return u

        a = member('a@t.local', 'male', self.plan_m, today - timedelta(days=40), today + timedelta(days=50))
        member('b@t.local', 'male', self.plan_m, today - timedelta(days=60), today - timedelta(days=1))   # lapsed
        f = member('c@t.local', 'female', self.plan_f, today - timedelta(days=10), today + timedelta(days=20))

        def pay(user, side, desc, amount, kind='subscription'):
            with using_side(side):
                Transaction.objects.create(member=user, transaction_id=f'T{Transaction._base_manager.count()}',
                                           description=desc, transaction_type=kind, amount=Decimal(amount),
                                           status='settled')
        pay(a, 'male', 'Membership renewal — Pro (1 mo)', '100')
        pay(a, 'male', 'Shop order', '50', 'retail')
        pay(f, 'female', 'Membership — Pro (1 mo)', '120')
        pay(f, 'female', 'Membership extension — 1 mo (desk)', '120')
        with using_side('male'):
            CheckIn.objects.create(member=a, check_out_time=now, duration_minutes=60)
            CheckIn.objects.create(member=a, check_out_time=now, duration_minutes=90)
        with using_side('female'):
            CheckIn.objects.create(member=f, duration_minutes=None)          # in the gym now

        self.client.force_authenticate(self.owner)

    def get(self, side):
        r = self.client.get('/api/owner/dashboard/', {'side': side})          # ?side= still works
        self.assertEqual(r.status_code, 200, r.data)
        return r.data

    def test_both_gyms_together(self):
        d = self.get('all')
        k = d['kpis']
        self.assertEqual(k['active_members'], 2)
        self.assertEqual(k['members_total'], 3)
        self.assertEqual(k['renewals_this_month'], 2)
        self.assertEqual(k['revenue_this_month'], 390.0)
        self.assertEqual(k['in_gym_now'], 1)
        cur = d['monthly'][-1]
        self.assertTrue(cur['partial'])
        self.assertEqual(cur['revenue_by_type'], {'subscription': 340.0, 'retail': 50.0})
        self.assertEqual(cur['visits'], 3)
        self.assertEqual(cur['avg_visit_minutes'], 75)
        self.assertEqual(set(d['by_branch']), {'male', 'female'})
        self.assertEqual([b['id'] for b in d['branches']], ['male', 'female'])
        this_month = d['forecast']['this_month']
        self.assertGreaterEqual(this_month['revenue']['value'], 390.0)          # never below what already happened
        self.assertEqual(this_month['revenue']['so_far'], 390.0)
        self.assertEqual(k['revenue_same_days_last_month'], 0.0)
        self.assertEqual(d['by_branch']['female']['active_members'], 1)
        self.assertEqual(len(d['monthly']), 25)
        self.assertEqual(len(d['forecast']['months']), 12)
        for key in ('new_members', 'renewals', 'not_renewed', 'revenue', 'visits', 'hours_in_gym'):
            self.assertIn(key, d['forecast']['next_12'])

    def test_one_gym_at_a_time(self):
        m, f = self.get('male')['kpis'], self.get('female')['kpis']
        self.assertEqual((m['active_members'], f['active_members']), (1, 1))
        self.assertEqual((m['revenue_this_month'], f['revenue_this_month']), (150.0, 240.0))
        self.assertEqual((m['renewals_this_month'], f['renewals_this_month']), (1, 1))
        lapsed_male = sum(r['not_renewed'] for r in self.get('male')['monthly'])
        self.assertEqual(lapsed_male, 1)
        self.assertNotIn('by_branch', self.get('male'))
        self.assertEqual(self.client.get('/api/owner/dashboard/', {'branch': 'female'}).data['kpis']['active_members'], 1)

    def test_staff_and_shifts(self):
        from apps.staff.models import StaffProfile, StaffShift
        coach = User.objects.create_user(username='c', email='coach@t.local', password=PW, role='trainer')
        StaffProfile.objects.create(user=coach, department='coaching')
        StaffShift.objects.create(user=coach, clock_in=timezone.now() - timedelta(hours=2))
        with using_side('female'):
            desk = User.objects.create_user(username='d', email='desk@t.local', password=PW, role='receptionist',
                                            side='female')
        staff = self.get('all')['staff']
        self.assertEqual(staff['total'], 2)
        self.assertEqual(staff['coaches'], 1)
        self.assertEqual([p['name'] for p in staff['on_shift_now']], [coach.get_full_name() or coach.email])
        row = next(p for p in staff['people'] if p['id'] == coach.id)
        self.assertTrue(row['on_shift'])
        self.assertAlmostEqual(row['hours_month'], 2.0, delta=0.1)
        self.assertEqual(self.get('female')['staff']['total'], 1)
        self.assertIsNotNone(desk)
