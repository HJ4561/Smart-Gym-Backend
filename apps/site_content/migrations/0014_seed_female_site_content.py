from django.db import migrations


def seed_female(apps, schema_editor):
    """The female gym's website texts and images (its own layout), editable in its Admin → Site Content."""
    from apps.site_content.seeding import seed
    seed(apps.get_model('site_content', 'SiteText'), apps.get_model('site_content', 'SiteImage'), side='female')


class Migration(migrations.Migration):
    dependencies = [('site_content', '0013_remove_siteitem_uniq_item_slug_per_collection_and_more')]

    operations = [migrations.RunPython(seed_female, migrations.RunPython.noop)]
