"""
Seed site texts and image slots from seed/texts.json and seed/images.json
(exported from the public site's src/i18n/strings.js and its IMG constants) for the male gym, and from
seed/female_texts.json and seed/female_images.json (exported from the female site's text modules by its
src/i18n/siteContent.js) for the female gym. Each gym has its own website, so its own slots.

Safe to run repeatedly: new slots are added; for existing slots the shipped
defaults are refreshed, and the live value follows them only if an admin
hasn't customised it. Admin edits are never overwritten.
"""
import json
from pathlib import Path

from .models import PAGES

SEED_DIR = Path(__file__).resolve().parent / 'seed'


def _image_label(key, page):
    rest = key.split('.', 1)[1] if '.' in key else key
    return f"{PAGES.get(page, page)} — {rest.replace('.', ' ').replace('_', ' ')}"


SEED_FILES = {'male': ('texts.json', 'images.json'), 'female': ('female_texts.json', 'female_images.json')}


def seed(SiteText, SiteImage, side='male'):
    """Takes the model classes so a data migration can pass historical models. Seeds one gym's website."""
    text_file, image_file = SEED_FILES[side]
    texts = json.loads((SEED_DIR / text_file).read_text(encoding='utf-8'))
    images = json.loads((SEED_DIR / image_file).read_text(encoding='utf-8'))
    stats = {'texts_added': 0, 'texts_refreshed': 0, 'images_added': 0, 'images_refreshed': 0}
    # _base_manager: every row of this side, whatever side the current request belongs to. Migrations from before
    # the two gyms pass models without a side: everything was the male gym then.
    has_side = any(f.name == 'side' for f in SiteText._meta.get_fields())
    side_kw = {'side': side} if has_side else {}
    if not has_side and side != 'male':
        return stats
    texts_qs = SiteText._base_manager.filter(**side_kw)
    images_qs = SiteImage._base_manager.filter(**side_kw)

    existing = {t.key: t for t in texts_qs}
    new_rows = []
    for row in texts:
        obj = existing.get(row['key'])
        if obj is None:
            new_rows.append(SiteText(key=row['key'], page=row['page'], en=row['en'], ar=row['ar'],
                                     default_en=row['en'], default_ar=row['ar'], **side_kw))
            continue
        if (obj.default_en, obj.default_ar) == (row['en'], row['ar']):
            continue
        untouched = (obj.en, obj.ar) == (obj.default_en, obj.default_ar)
        obj.default_en, obj.default_ar = row['en'], row['ar']
        if untouched:
            obj.en, obj.ar = row['en'], row['ar']
        obj.save(update_fields=['default_en', 'default_ar', 'en', 'ar'])
        stats['texts_refreshed'] += 1
    SiteText.objects.bulk_create(new_rows, batch_size=500)
    stats['texts_added'] = len(new_rows)

    existing = {i.key: i for i in images_qs}
    for row in images:
        obj = existing.get(row['key'])
        if obj is None:
            SiteImage._base_manager.create(key=row['key'], page=row['page'], **side_kw,
                                           label=_image_label(row['key'], row['page']),
                                           default_url=row['default_url'])
            stats['images_added'] += 1
        elif obj.default_url != row['default_url']:
            obj.default_url = row['default_url']
            obj.save(update_fields=['default_url'])
            stats['images_refreshed'] += 1
    return stats


def seed_collections(SiteItem, only_empty=True):
    """
    Create the shipped facilities/articles from seed/collections.json. By default
    only for collections that have no items yet, so deleted items don't come back.
    """
    from .collections import make_slug, schema_for

    rows = json.loads((SEED_DIR / 'collections.json').read_text(encoding='utf-8'))
    created = 0
    for name in {r['collection'] for r in rows}:
        if only_empty and SiteItem.objects.filter(collection=name).exists():
            continue
        for row in (r for r in rows if r['collection'] == name):
            item = SiteItem(collection=name, order=row['order'], data=row['data'],
                            default_image_url=row.get('default_image_url', ''))
            if schema_for(name)['has_slug']:
                item.slug = make_slug(SiteItem, name, row['data'])
            item.save()
            created += 1
    return created
