from django.db import migrations, models

OLD = 'Payments run through Stripe Checkout. Fulfillment jobs queue after payment.'
NEW = 'Pay securely with Stripe, Fox Pay or PayPal. Orders are sent for fulfillment after payment.'


def replace_default_footer(apps, schema_editor):
    """Update the footer only where it is still the old default."""
    apps.get_model('catalog', 'StoreSettings').objects.filter(footer_text=OLD).update(footer_text=NEW)


class Migration(migrations.Migration):

    dependencies = [
        ('catalog', '0010_normalize_variant_size_labels'),
    ]

    operations = [
        migrations.AlterField(
            model_name='storesettings',
            name='footer_text',
            field=models.CharField(default=NEW, max_length=255),
        ),
        migrations.RunPython(replace_default_footer, migrations.RunPython.noop),
    ]
