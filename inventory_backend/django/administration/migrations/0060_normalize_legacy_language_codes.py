from django.db import migrations
from django.db.models import Exists, OuterRef

LEGACY_LANGUAGE_CODES = {'pt-BR': 'pt', 'en-US': 'en'}


def normalize_language_codes(apps, schema_editor):
    Map_configuration = apps.get_model('administration', 'Map_configuration')
    NameTranslation = apps.get_model('administration', 'NameTranslation')

    for legacy, current in LEGACY_LANGUAGE_CODES.items():
        Map_configuration.objects.filter(default_content_language=legacy).update(default_content_language=current)

        legacy_translations = NameTranslation.objects.filter(language_code=legacy)
        current_translation = NameTranslation.objects.filter(
            content_type_id=OuterRef('content_type_id'),
            object_id=OuterRef('object_id'),
            language_code=current,
        )
        legacy_translations.filter(Exists(current_translation)).delete()
        legacy_translations.update(language_code=current)


class Migration(migrations.Migration):

    dependencies = [
        ('administration', '0059_rename_display_name_link_name_and_more'),
    ]

    operations = [
        migrations.RunPython(normalize_language_codes, migrations.RunPython.noop),
    ]
