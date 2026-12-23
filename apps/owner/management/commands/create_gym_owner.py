"""
Create the owner's account — it sees both gyms on the owner dashboard (read-only) and signs in from
either gym's website or app.

    python manage.py create_gym_owner --email owner@example.com --first-name Ahmed

Asks for the password (typed twice, not shown). The owner sets up 2-step verification at first sign-in.
Refuses an email already used at either gym, and a second owner (there is one owner account).
"""
import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.core.sides import MALE, using_side


class Command(BaseCommand):
    help = "Create the owner's account (both gyms, read-only owner dashboard)."

    def add_arguments(self, parser):
        parser.add_argument('--email', required=True)
        parser.add_argument('--first-name', required=True)
        parser.add_argument('--last-name', default='')

    def handle(self, *args, **opts):
        from apps.accounts.models import User
        from apps.core.validators import email_error
        email = opts['email'].strip().lower()
        msg = email_error(email)
        if msg:
            raise CommandError(msg)
        current = User._base_manager.filter(role='owner').first()
        if current:
            raise CommandError(f'There is already an owner ({current.email}). The gym has one owner account.')
        if User._base_manager.filter(email__iexact=email).exists():
            raise CommandError('This email already has an account (at one of the two gyms).')
        password = getpass.getpass('Password: ')
        if password != getpass.getpass('Password again: '):
            raise CommandError('The two passwords are different.')
        user = User(email=email, username=email, role='owner', first_name=opts['first_name'].strip(),
                    last_name=opts['last_name'].strip(), side=MALE, is_verified=True, is_active=True)
        try:
            validate_password(password, user)
        except ValidationError as e:
            raise CommandError(' '.join(e.messages))
        user.set_password(password)
        with using_side(MALE):
            user.save()
        self.stdout.write(self.style.SUCCESS(
            f'Owner {email} created. Sign in on either gym\'s website or app to open the owner dashboard.'))
