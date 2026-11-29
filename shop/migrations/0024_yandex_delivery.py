from decimal import Decimal

from django.db import migrations, models


def add_yandex(apps, schema_editor):
    DeliveryMethod = apps.get_model('shop', 'DeliveryMethod')
    if DeliveryMethod.objects.filter(code='yandex', is_active=True).exists():
        return
    DeliveryMethod.objects.create(
        code='yandex',
        name='Яндекс Доставка',
        description='До пункта выдачи.',
        eta='2–6 дней',
        price=Decimal('390.00'),
        requires_address=True,
        is_active=True,
        sort_order=3,
    )


def remove_yandex(apps, schema_editor):
    DeliveryMethod = apps.get_model('shop', 'DeliveryMethod')
    DeliveryMethod.objects.filter(code='yandex', name='Яндекс Доставка').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0023_courier_instead_of_post'),
    ]

    operations = [
        migrations.AddField(
            model_name='brand',
            name='offers_yandex',
            field=models.BooleanField(default=True, verbose_name='Яндекс Доставка'),
        ),
        migrations.AddField(
            model_name='product',
            name='offers_yandex',
            field=models.BooleanField(default=True, verbose_name='Яндекс Доставка'),
        ),
        migrations.AlterField(
            model_name='deliverymethod',
            name='code',
            field=models.CharField(
                blank=True,
                choices=[
                    ('', 'Другой'),
                    ('cdek', 'СДЭК'),
                    ('yandex', 'Яндекс Доставка'),
                    ('courier', 'Курьер'),
                    ('pickup', 'Самовывоз'),
                ],
                default='',
                max_length=16,
                verbose_name='Код способа',
            ),
        ),
        migrations.RunPython(add_yandex, remove_yandex),
    ]
