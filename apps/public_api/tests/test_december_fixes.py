"""Fixes from the December testing round (both gyms)."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.core import sides
from apps.members.models import Membership, MembershipPlan
from apps.notifications.models import Notification
from apps.payments.gateway import record_transaction
from apps.shop.models import Product, ProductCategory
from apps.workouts.models import Exercise

User = get_user_model()
def png_bytes():
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new('RGB', (4, 4), 'red').save(buf, 'PNG')
    return buf.getvalue()


class DecemberFixesTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='ad', email='ad@t.local', password='x', role='admin')
        self.member = User.objects.create_user(username='me', email='me@t.local', password='x', first_name='Sara')
        plan = MembershipPlan.objects.create(name='pro', display_name='Pro', price_monthly=Decimal('200'),
                                             price_annual=Decimal('2000'))
        today = timezone.localdate()
        Membership.objects.create(member=self.member, plan=plan, start_date=today,
                                  expiry_date=today + timedelta(days=30), iqama_number='2123456789')

    def test_new_female_site_is_the_female_gym(self):
        request = RequestFactory().get('/', HTTP_ORIGIN='https://smart-gym-female.vercel.app')
        self.assertEqual(sides.side_of_request(request), 'female')
        request = RequestFactory().get('/', HTTP_ORIGIN='https://smart-gym-female.vercel.app/')
        self.assertEqual(sides.side_of_request(request), 'female')
        request = RequestFactory().get('/', HTTP_ORIGIN='https://female-smart-gym.vercel.app')   # old female site
        self.assertEqual(sides.side_of_request(request), 'female')
        from django.conf import settings
        self.assertEqual(settings.FEMALE_FRONTEND_ORIGINS[0], 'https://smart-gym-female.vercel.app')
        request = RequestFactory().get('/', HTTP_ORIGIN='https://gym-member-and-admin.vercel.app')
        self.assertEqual(sides.side_of_request(request), 'male')

    def test_refunds_count_in_the_payments_summary(self):
        record_transaction(self.member, 'Class session', 'class', Decimal('50'), 'Card', 'p1', email=False, invoice=False)
        record_transaction(self.member, 'Refund — Class session', 'refund', Decimal('-50'), 'Card', 'r1',
                           email=False, invoice=False)
        self.client.force_authenticate(self.member)
        data = self.client.get('/api/payments/summary/').data
        self.assertEqual(data['refunded_amount'], 50.0)
        self.assertEqual(data['total_spent'], 50.0)

    def test_member_file_shows_the_iqama(self):
        self.client.force_authenticate(self.admin)
        data = self.client.get(f'/api/admin/members/{self.member.id}/').data
        self.assertEqual(data['membership']['iqama_number'], '2123456789')
        self.assertEqual(data['iqama_number'], '2123456789')

    def test_meal_log_checks_each_field(self):
        self.client.force_authenticate(self.member)
        r = self.client.post('/api/nutrition/meals/', {'meal_type': 'lunch', 'description': ' ', 'calories': '0',
                                                       'protein_g': '900', 'fats_g': '2.55'}, format='json')
        self.assertEqual(r.status_code, 400)
        for field in ('description', 'calories', 'protein_g', 'fats_g'):
            self.assertIn(field, r.data)
        r = self.client.post('/api/nutrition/meals/', {'description': 'Rice'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('meal_type', r.data)
        self.assertIn('calories', r.data)
        r = self.client.post('/api/nutrition/meals/', {'meal_type': 'lunch', 'description': 'Chicken and rice',
                                                       'calories': 650, 'protein_g': '45.5', 'carbs_g': '',
                                                       'fats_g': 12}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data['calories'], 650)
        self.assertEqual(float(r.data['carbs_g']), 0)

    def test_meal_shows_for_the_nutritionist(self):
        from apps.admin_api.nutrition_ops import meal_days
        self.client.force_authenticate(self.member)
        self.client.post('/api/nutrition/meals/', {'meal_type': 'dinner', 'description': 'Salmon', 'calories': 500},
                         format='json')
        days = meal_days(self.member, 14)
        self.assertEqual(days[0]['meals'][0]['description'], 'Salmon')

    @override_settings(STORAGES={'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
                                 'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
    def test_machine_photo_upload(self):
        ex = Exercise.objects.create(name='Leg Press', category='machine', primary_muscle='quads')
        self.client.force_authenticate(self.admin)
        r = self.client.post(f'/api/admin/machines/{ex.id}/image/',
                             {'image': SimpleUploadedFile('a.txt', b'nope', content_type='text/plain')})
        self.assertEqual(r.status_code, 400)
        r = self.client.post(f'/api/admin/machines/{ex.id}/image/',
                             {'image': SimpleUploadedFile('a.png', png_bytes(), content_type='image/png')})
        self.assertEqual(r.status_code, 200, r.data)
        ex.refresh_from_db()
        self.assertTrue(ex.image_url)
        self.assertEqual(r.data['image_url'], ex.image_url)

    def test_profile_photo_must_be_an_image(self):
        self.client.force_authenticate(self.member)
        r = self.client.patch('/api/auth/me/', {'avatar': SimpleUploadedFile('a.gif', b'GIF89a', content_type='image/gif')},
                              format='multipart')
        self.assertEqual(r.status_code, 400)
        self.assertIn('avatar', r.data)

    def test_body_scan_notification_opens_the_profile(self):
        self.client.force_authenticate(self.admin)
        r = self.client.post(f'/api/admin/nutrition/members/{self.member.id}/scans/',
                             {'scan_date': str(timezone.localdate()), 'weight_kg': 70, 'body_fat_percent': 20,
                              'lean_mass_kg': 50, 'fat_mass_kg': 14}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        n = Notification.objects.filter(recipient=self.member, category='nutrition').latest('id')
        self.assertEqual(n.action_path, '/dashboard/profile')

    def test_rejected_removal_says_not_approved(self):
        shop = User.objects.create_user(username='sh', email='sh@t.local', password='x', role='shop_manager')
        cat = ProductCategory.objects.create(key='protein', name='Protein')
        p = Product.objects.create(category=cat, name='Whey', sku='PRO-0001', price=Decimal('99'), stock_quantity=5)
        self.client.force_authenticate(shop)
        self.assertEqual(self.client.delete(f'/api/admin/shop/products/{p.id}/').status_code, 202)
        self.client.force_authenticate(self.admin)
        cr = self.client.get('/api/admin/approvals/').data['results'][0]
        r = self.client.post(f"/api/admin/approvals/{cr['id']}/reject/", {'note': 'Still selling it'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        n = Notification.objects.filter(recipient=shop).latest('id')
        self.assertTrue(n.title.startswith('Not approved'), n.title)
        self.assertNotIn('It’s live now', n.message)
        self.assertTrue(Product.objects.filter(id=p.id).exists())

    def test_approved_removal_says_removed(self):
        shop = User.objects.create_user(username='sh2', email='sh2@t.local', password='x', role='shop_manager')
        cat = ProductCategory.objects.create(key='minerals', name='Calcium')
        self.client.force_authenticate(shop)
        self.assertEqual(self.client.delete(f'/api/admin/shop/categories/{cat.id}/').status_code, 202)
        self.client.force_authenticate(self.admin)
        cr = self.client.get('/api/admin/approvals/').data['results'][0]
        self.assertEqual(self.client.post(f"/api/admin/approvals/{cr['id']}/approve/", {}, format='json').status_code, 200)
        n = Notification.objects.filter(recipient=shop).latest('id')
        self.assertTrue(n.title.startswith('Removed'), n.title)
        self.assertNotIn('live now', n.message)


class FemaleSiteContentTests(APITestCase):
    """The female website's texts and images are its own, edited in the female admin."""
    FEMALE = {'HTTP_ORIGIN': 'https://smart-gym-female.vercel.app'}
    MALE = {'HTTP_ORIGIN': 'https://smart-gym-three.vercel.app'}

    def test_each_gym_gets_its_own_site_content(self):
        female = self.client.get('/api/public/site-content/', **self.FEMALE).data
        male = self.client.get('/api/public/site-content/', **self.MALE).data
        self.assertIn('home.homeHero.titleLines.0', female['texts'])
        self.assertNotIn('home.homeHero.titleLines.0', male['texts'])
        self.assertTrue(male['texts'])
        self.assertTrue(set(male['texts']).isdisjoint({'ct.contactHero.tag', 'svc.servicesHero.title'}))
        row = female['texts']['ct.contactHero.tag']
        self.assertEqual(row['en'], 'Contact & Concierge')
        self.assertTrue(row['ar'])
        self.assertTrue(any(k.startswith('home.') for k in female['images']))

    def test_female_admin_edits_the_female_site(self):
        from apps.core import sides
        with sides.using_side('female'):
            admin = User.objects.create_user(username='fa', email='fa@t.local', password='x', role='admin')
        self.client.force_authenticate(admin)
        pages = self.client.get('/api/admin/site-content/pages/', **self.FEMALE).data
        self.assertIn('mem', [p['page'] for p in pages])
        r = self.client.patch('/api/admin/site-content/texts/ct.contactHero.tag/', {'en': 'Talk to us', 'ar': 'تواصلي معنا'},
                              format='json', **self.FEMALE)
        self.assertEqual(r.status_code, 200, r.data)
        female = self.client.get('/api/public/site-content/', **self.FEMALE).data
        self.assertEqual(female['texts']['ct.contactHero.tag']['en'], 'Talk to us')
