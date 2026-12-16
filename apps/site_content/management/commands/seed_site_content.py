from django.core.management.base import BaseCommand

from apps.site_content.models import SiteImage, SiteText
from apps.site_content.seeding import seed


class Command(BaseCommand):
    help = 'Add/refresh public-site text and image slots from apps/site_content/seed/ (never overwrites admin edits).'

    def handle(self, *args, **options):
        for side in ('male', 'female'):
            stats = seed(SiteText, SiteImage, side=side)
            self.stdout.write(self.style.SUCCESS(f'{side}: ' + ', '.join(f'{k}={v}' for k, v in stats.items())))
