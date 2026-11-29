"""Run with: python manage.py test"""
import io
import tempfile
from decimal import Decimal
from pathlib import Path
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image
from .images import card_storage_name
from .models import SIZE_ORDER, Brand, BrandManager, BrandMessage, Product, ProductImage, ProductVariant


User = get_user_model()


def sample_png(name='test.png'):
    output = io.BytesIO()
    Image.new('RGB', (30, 30), color='#333333').save(output, format='PNG')
    return SimpleUploadedFile(name, output.getvalue(), content_type='image/png')


def sample_jpeg(name='wide.jpg', size=(2000, 1400), exif_orientation=None):
    output = io.BytesIO()
    image = Image.new('RGB', size, color='#445566')
    kwargs = {'format': 'JPEG', 'quality': 90}
    if exif_orientation:
        exif = Image.Exif()
        exif[274] = exif_orientation
        kwargs['exif'] = exif.tobytes()
    image.save(output, **kwargs)
    return SimpleUploadedFile(name, output.getvalue(), content_type='image/jpeg')


def mail_path(body):
    marker = 'http://127.0.0.1:8000'
    start = body.index(marker)
    return body[start + len(marker):].split()[0]


def variant_payload(product=None):
    data = {
        'offers_cdek': 'on',
        'offers_yandex': 'on',
        'offers_courier': 'on',
        'weight_grams': '500',
    }
    variants = list(product.variants.all()) if product and product.pk else []
    if not variants:
        data['offer_M'] = 'on'
        data['stock_M'] = '5'
        return data
    legacy_index = 0
    for variant in variants:
        if variant.size in SIZE_ORDER:
            data[f'offer_{variant.size}'] = 'on'
            data[f'stock_{variant.size}'] = str(variant.stock_quantity)
        else:
            data[f'legacy_name_{legacy_index}'] = variant.size
            data[f'offer_legacy_{legacy_index}'] = 'on'
            data[f'stock_legacy_{legacy_index}'] = str(variant.stock_quantity)
            legacy_index += 1
    return data


@override_settings(RATELIMIT_ENABLE=False)
class StoreTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user(username='manager', password='SecurePass813!', is_staff=True, is_superuser=True)
        cls.customer = User.objects.create_user(username='buyer', password='SecurePass813!')
        cls.brand = Brand.objects.create(name='ПУСТОТА', slug='pustota')
        cls.product = Product.objects.create(brand=cls.brand, title='Тестовая футболка', description='Мягкий хлопок', price=Decimal('2990.00'), is_featured=True)
        ProductVariant.objects.bulk_create([
            ProductVariant(product=cls.product, size=size, stock_quantity=5)
            for size in ('S', 'M', 'L', 'XL')
        ])

    def test_home_and_catalog(self):
        self.assertContains(self.client.get(reverse('home')), self.product.title)
        self.assertContains(self.client.get(reverse('catalog')), self.product.title)

    def test_yandex_verification_file(self):
        response = self.client.get('/yandex_64e4bd290b97df47.html')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Verification: 64e4bd290b97df47')

    def test_google_verification_file(self):
        response = self.client.get('/googleaa830e61bb557a81.html')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'google-site-verification: googleaa830e61bb557a81.html')

    def test_home_selection_changes_between_loads(self):
        for index in range(6):
            Product.objects.create(
                brand=self.brand, title=f'Подборка {index}', description='Хлопок',
                price=Decimal('1000.00'), is_featured=True,
            )
        hidden = Product.objects.create(
            brand=self.brand, title='Не на главной', description='Хлопок',
            price=Decimal('1000.00'), is_featured=False,
        )
        seen = set()
        for _ in range(16):
            response = self.client.get(reverse('home'))
            shown = response.context['featured']
            self.assertEqual(len(shown), 4)
            self.assertTrue(all(item.is_featured for item in shown))
            self.assertNotIn(hidden, shown)
            seen.add(tuple(item.pk for item in shown))
        self.assertGreater(len(seen), 1)

    def test_product_detail(self):
        response = self.client.get(self.product.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Мягкий хлопок')
        self.assertContains(response, '500 г')

    def test_search(self):
        self.assertContains(self.client.get(reverse('catalog'), {'q': 'хлопок'}), self.product.title)
        self.assertNotContains(self.client.get(reverse('catalog'), {'q': 'несуществующий'}), self.product.title)

    def test_catalog_can_sort_in_stock_first(self):
        stocked = Product.objects.create(
            brand=self.brand, title='Есть остаток', description='В наличии', price=Decimal('2100.00'),
        )
        ProductVariant.objects.create(product=stocked, size='M', stock_quantity=4)
        preorder = Product.objects.create(
            brand=self.brand, title='Только предзаказ', description='Шьём', price=Decimal('2200.00'),
            allow_preorder=True,
        )
        ProductVariant.objects.create(product=preorder, size='M', stock_quantity=0)
        empty = Product.objects.create(
            brand=self.brand, title='Нет в наличии', description='Пусто', price=Decimal('2300.00'),
        )
        ProductVariant.objects.create(product=empty, size='M', stock_quantity=0)
        response = self.client.get(reverse('catalog'), {'sort': 'stock'})
        self.assertContains(response, 'Сначала в наличии')
        body = response.content.decode()
        self.assertLess(body.index('Есть остаток'), body.index('Нет в наличии'))
        self.assertLess(body.index('Только предзаказ'), body.index('Нет в наличии'))
        self.assertContains(response, 'Нет в наличии')

    def test_private_product_hidden_from_catalog(self):
        self.product.is_published = False
        self.product.save()
        self.assertEqual(self.client.get(self.product.get_absolute_url()).status_code, 404)
        self.assertNotContains(self.client.get(reverse('catalog')), self.product.title)

    def test_registration(self):
        resp = self.client.post(reverse('register'), {
            'username': 'new_person', 'email': 'buyer@example.com',
            'password1': 'HardToGuess837!', 'password2': 'HardToGuess837!',
        })
        self.assertRedirects(resp, reverse('account_email'))
        person = User.objects.get(username='new_person')
        self.assertIsNone(person.profile.email_verified_at)
        self.assertTrue(User.objects.filter(username='new_person').exists())
        self.assertEqual(str(self.client.session['_auth_user_id']), str(User.objects.get(username='new_person').pk))

    def test_anonymous_cannot_add_product(self):
        response = self.client.get(reverse('product_create'))
        self.assertRedirects(response, '/login/?next=/products/add/')

    def test_normal_user_cannot_add_product(self):
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse('product_create')).status_code, 403)
        self.assertEqual(self.client.post(reverse('product_create'), {'title': 'Not allowed'}).status_code, 403)

    def test_staff_create_and_upload_multiple_pictures(self):
        with tempfile.TemporaryDirectory() as temp:
            with override_settings(MEDIA_ROOT=temp):
                self.client.force_login(self.staff)
                response = self.client.post(reverse('product_create'), {
                    'brand': self.brand.pk, 'title': 'Новая футболка', 'description': 'Описание вещи', 'price': '3990',
                    'color': 'Чёрный', 'is_published': 'on',
                    'cover': sample_png('cover.png'),
                    'gallery_images': [sample_png('a.png'), sample_png('b.png')],
                    **variant_payload(),
                })
                item = Product.objects.get(title='Новая футболка')
                self.assertRedirects(response, item.get_absolute_url())
                self.assertEqual(item.images.count(), 2)
                self.assertTrue(item.cover.name)
                with Image.open(item.cover.path) as cover:
                    cover.load()

    def test_first_photo_becomes_the_card_and_the_rest_open_beside_it(self):
        def color_png(name, color):
            output = io.BytesIO()
            Image.new('RGB', (32, 32), color).save(output, format='PNG')
            return SimpleUploadedFile(name, output.getvalue(), content_type='image/png')

        def pixel(path):
            with Image.open(path) as image:
                return image.convert('RGB').getpixel((4, 4))

        with tempfile.TemporaryDirectory() as temp:
            with override_settings(MEDIA_ROOT=temp):
                self.client.force_login(self.staff)
                form = self.client.get(reverse('product_create'))
                self.assertContains(form, 'Первая фотография станет карточкой')
                self.assertContains(form, 'name="product_photos"')
                response = self.client.post(reverse('product_create'), {
                    'brand': self.brand.pk, 'title': 'Три ракурса', 'description': 'Описание вещи', 'price': '3990',
                    'color': 'Чёрный', 'is_published': 'on',
                    'product_photos': [
                        color_png('first.png', (220, 20, 20)),
                        color_png('second.png', (20, 180, 40)),
                        color_png('third.png', (20, 40, 210)),
                    ],
                    **variant_payload(),
                })
                item = Product.objects.get(title='Три ракурса')
                self.assertRedirects(response, item.get_absolute_url())
                self.assertEqual(item.images.count(), 2)
                self.assertGreater(pixel(item.cover.path)[0], 180)
                extras = list(item.images.order_by('sort_order', 'pk'))
                self.assertGreater(pixel(extras[0].image.path)[1], 140)
                self.assertGreater(pixel(extras[1].image.path)[2], 170)
                page = self.client.get(item.get_absolute_url())
                self.assertContains(page, 'data-gallery-lightbox')
                self.assertContains(page, 'Следующее фото')
                self.assertContains(page, 'Предыдущее фото')
                body = page.content.decode()
                self.assertLess(body.index(Path(item.cover.name).name), body.index(Path(extras[0].image.name).name))

                kept = item.cover.name
                edited = self.client.post(reverse('product_edit', kwargs={'slug': item.slug}), {
                    'brand': self.brand.pk, 'title': 'Три ракурса', 'description': 'Описание вещи', 'price': '3990',
                    'color': 'Чёрный', 'is_published': 'on',
                    'product_photos': [color_png('fourth.png', (240, 220, 20))],
                    **variant_payload(item),
                })
                self.assertEqual(edited.status_code, 302)
                item.refresh_from_db()
                self.assertEqual(item.cover.name, kept)
                self.assertEqual(item.images.count(), 3)

    def test_phone_sized_upload_is_saved_from_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            with override_settings(MEDIA_ROOT=temp, FILE_UPLOAD_MAX_MEMORY_SIZE=1):
                self.client.force_login(self.staff)
                response = self.client.post(reverse('product_create'), {
                    'brand': self.brand.pk, 'title': 'Фото с телефона', 'description': 'Описание вещи', 'price': '3990',
                    'color': 'Чёрный', 'is_published': 'on',
                    'product_photos': [sample_png('phone.png'), sample_png('back.png')],
                    **variant_payload(),
                })
                item = Product.objects.get(title='Фото с телефона')
                self.assertRedirects(response, item.get_absolute_url())
                self.assertTrue(item.cover.name.endswith('.webp'))
                self.assertEqual(item.images.count(), 1)

    def test_bad_gallery_image_rejected(self):
        self.client.force_login(self.staff)
        response = self.client.post(reverse('product_create'), {
            'brand': self.brand.pk, 'title': 'С плохим фото', 'description': 'Описание', 'price': '1000',
            'color': 'Чёрный', 'is_published': 'on',
            'gallery_images': SimpleUploadedFile('wrong.png', b'not a real picture', content_type='image/png'),
            **variant_payload(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Product.objects.filter(title='С плохим фото').exists())

    def test_staff_can_edit_and_remove_gallery_image(self):
        with tempfile.TemporaryDirectory() as temp:
            with override_settings(MEDIA_ROOT=temp):
                image = ProductImage.objects.create(product=self.product, image=sample_png())
                self.client.force_login(self.staff)
                response = self.client.post(reverse('product_edit', kwargs={'slug': self.product.slug}), {
                    'brand': self.brand.pk, 'title': 'Изменённое название', 'description': 'Новый текст', 'price': '3490',
                    'color': 'Белый', 'is_published': 'on',
                    'delete_images': [str(image.pk)],
                    **variant_payload(self.product),
                })
                self.assertEqual(response.status_code, 302)
                self.product.refresh_from_db()
                self.assertEqual(self.product.title, 'Изменённое название')
                self.assertFalse(self.product.images.exists())

    def test_large_upload_is_display_webp_and_lists_use_the_card(self):
        with tempfile.TemporaryDirectory() as temp:
            with override_settings(MEDIA_ROOT=temp):
                item = Product.objects.create(
                    brand=self.brand, title='Широкая фотография', description='Тест размера', price=Decimal('1500.00'),
                )
                item.cover.save('camera.jpg', sample_jpeg(), save=True)
                with Image.open(item.cover.path) as cover:
                    self.assertEqual(cover.format, 'WEBP')
                    self.assertLessEqual(max(cover.size), 1600)
                    self.assertGreater(max(cover.size), 720)
                card_name = card_storage_name(item.cover.name)
                self.assertTrue(default_storage.exists(card_name))
                with Image.open(default_storage.path(card_name)) as card:
                    self.assertLessEqual(max(card.size), 720)
                catalog = self.client.get(reverse('catalog'))
                self.assertContains(catalog, Path(card_name).name)
                self.assertNotContains(catalog, Path(item.cover.name).name)
                detail = self.client.get(item.get_absolute_url())
                self.assertContains(detail, Path(item.cover.name).name)
                self.assertContains(detail, 'fetchpriority="high"')
                self.assertNotContains(detail, 'data-gallery-open')
                self.assertNotContains(detail, 'thumbnail-grid')
                ProductVariant.objects.create(product=item, size='M', stock_quantity=3)
                self.client.post(reverse('cart_add', args=[item.slug]), {'size': 'M', 'quantity': 1})
                cart = self.client.get(reverse('cart'))
                self.assertContains(cart, Path(card_name).name)
                item.cover.delete(save=True)
                self.assertFalse(default_storage.exists(card_name))

    def test_upload_applies_exif_orientation(self):
        with tempfile.TemporaryDirectory() as temp:
            with override_settings(MEDIA_ROOT=temp):
                item = Product.objects.create(
                    brand=self.brand, title='Повёрнутое фото', description='Тест', price=Decimal('1500.00'),
                )
                item.cover.save('turned.jpg', sample_jpeg('turned.jpg', size=(120, 40), exif_orientation=6), save=True)
                with Image.open(item.cover.path) as cover:
                    self.assertGreater(cover.size[1], cover.size[0])

    def test_optimize_command_rewrites_legacy_jpeg_once(self):
        with tempfile.TemporaryDirectory() as temp:
            with override_settings(MEDIA_ROOT=temp):
                item = Product.objects.create(
                    brand=self.brand, title='Старое фото', description='Тест', price=Decimal('1500.00'),
                )
                blob = io.BytesIO()
                Image.new('RGB', (1800, 1000), '#223344').save(blob, format='JPEG', quality=90)
                saved = default_storage.save('products/covers/legacy.jpg', ContentFile(blob.getvalue()))
                Product.objects.filter(pk=item.pk).update(cover=saved)
                call_command('optimize_product_images', stdout=io.StringIO())
                item.refresh_from_db()
                self.assertTrue(item.cover.name.endswith('.webp'))
                self.assertFalse(default_storage.exists(saved))
                with Image.open(item.cover.path) as cover:
                    self.assertEqual(cover.format, 'WEBP')
                    self.assertLessEqual(max(cover.size), 1600)
                self.assertTrue(default_storage.exists(card_storage_name(item.cover.name)))
                stored = item.cover.name
                call_command('optimize_product_images', stdout=io.StringIO())
                item.refresh_from_db()
                self.assertEqual(item.cover.name, stored)

    def test_unique_slugs(self):
        another = Product.objects.create(title=self.product.title, description='Другая', price=2000)
        self.assertNotEqual(another.slug, self.product.slug)

    def test_brand_filter_and_ticker_from_database(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'ПУСТОТА')
        other = Brand.objects.create(name='DISTRICT', slug='district')
        other_item = Product.objects.create(brand=other, title='Другая модель', description='Хлопок', price=3990)
        selected = self.client.get(reverse('catalog'), {'brand': other.slug})
        self.assertContains(selected, other_item.title)
        self.assertNotContains(selected, self.product.title)
        self.assertContains(self.client.get(reverse('home')), other.name)

    def test_new_product_uses_the_size_scale(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse('product_create'))
        self.assertContains(page, 'name="offer_XS"')
        self.assertContains(page, 'name="offer_3XL"')
        self.assertNotContains(page, 'Например, M')
        response = self.client.post(reverse('product_create'), {
            'brand': self.brand.pk, 'title': 'Ряд размеров', 'description': 'Описание вещи', 'price': '2500',
            'color': 'Чёрный', 'is_published': 'on',
            'offer_S': 'on', 'stock_S': '2',
            'offer_L': 'on', 'stock_L': '0',
            'offer_CUSTOM': 'on', 'stock_CUSTOM': '9',
            **variant_payload(),
        })
        self.assertEqual(response.status_code, 302)
        item = Product.objects.get(title='Ряд размеров')
        self.assertEqual(
            set(item.variants.values_list('size', 'stock_quantity')),
            {('M', 5), ('S', 2), ('L', 0)},
        )
        missing = self.client.post(reverse('product_create'), {
            'brand': self.brand.pk, 'title': 'Без размера', 'description': 'Описание', 'price': '2500',
            'color': 'Чёрный', 'is_published': 'on',
            'offers_cdek': 'on', 'offers_courier': 'on', 'weight_grams': '500',
        })
        self.assertEqual(missing.status_code, 200)
        self.assertContains(missing, 'Отметьте хотя бы один размер')
        self.assertFalse(Product.objects.filter(title='Без размера').exists())

    def test_size_buttons_start_unselected_and_only_real_sizes_show(self):
        self.product.variants.all().delete()
        ProductVariant.objects.bulk_create([
            ProductVariant(product=self.product, size='M', stock_quantity=2),
            ProductVariant(product=self.product, size='XL', stock_quantity=3),
        ])
        detail = self.client.get(self.product.get_absolute_url())
        self.assertContains(detail, 'data-size-picker')
        self.assertContains(detail, 'value="M"')
        self.assertContains(detail, 'value="XL"')
        self.assertNotContains(detail, 'value="S"')
        self.assertNotContains(detail, 'name="size" value="M" checked')
        self.assertContains(detail, 'ВЫБЕРИ РАЗМЕР')
        self.assertContains(detail, 'осталось 2')
        self.assertContains(detail, 'осталось 3')
        catalog = self.client.get(reverse('catalog'))
        self.assertNotContains(catalog, 'data-size-picker')
        self.assertContains(catalog, 'СМОТРЕТЬ')
        self.assertContains(catalog, 'card-sizes')
        self.assertContains(catalog, reverse('brand_storefront', args=[self.brand.slug]))
        self.assertNotContains(self.client.get(reverse('home')), 'card-sizes')

    def test_inactive_brand_hides_products(self):
        self.brand.is_active = False
        self.brand.save(update_fields=['is_active'])
        self.assertEqual(self.client.get(self.product.get_absolute_url()).status_code, 404)
        self.assertNotContains(self.client.get(reverse('catalog')), self.product.title)
        self.assertNotContains(self.client.get(reverse('home')), self.product.title)
        self.assertEqual(self.client.get(reverse('brand_storefront', args=[self.brand.slug])).status_code, 404)
        self.assertEqual(self.client.post(reverse('cart_add', args=[self.product.slug]), {'size': 'M', 'quantity': 1}).status_code, 404)

    def test_similar_brand_name_is_rejected(self):
        spoof = Brand(name='ПУСТ' + 'O' + 'ТА', slug='lookalike-brand')
        with self.assertRaises(ValidationError):
            spoof.full_clean()

    def test_product_shows_material_and_brand_chart(self):
        self.product.composition = '100% хлопок'
        self.product.fit = 'свободная'
        self.product.care = 'стирка при 30'
        self.product.save()
        self.brand.size_chart = 'M: 96–100'
        self.brand.save()
        response = self.client.get(self.product.get_absolute_url())
        self.assertContains(response, '100% хлопок')
        self.assertContains(response, 'свободная')
        self.assertContains(response, 'стирка при 30')
        self.assertContains(response, '96–100')

    def test_store_info_pages_are_linked(self):
        for name in ('info_delivery', 'info_returns', 'info_contacts'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        self.assertContains(self.client.get(reverse('home')), reverse('info_delivery'))
        delivery = self.client.get(reverse('info_delivery'))
        self.assertContains(delivery, 'Один заказ')
        self.assertContains(delivery, 'Самовывоз')
        self.assertContains(delivery, 'Яндекс Доставка')
        self.assertContains(delivery, '390')
        self.assertNotContains(delivery, 'не расчёт')
        self.assertNotContains(self.client.get(reverse('info_contacts')), 'для разработки')

    def test_buyer_delivery_is_cdek_and_courier(self):
        from .models import DeliveryMethod
        self.assertFalse(DeliveryMethod.objects.filter(name__contains='(демо)', is_active=True).exists())
        self.assertFalse(DeliveryMethod.objects.get(name='Доставка по городу').is_active)
        pickup = DeliveryMethod.objects.get(name='Самовывоз из мастерской')
        self.assertEqual(pickup.code, DeliveryMethod.PICKUP)
        self.assertTrue(pickup.is_active)
        self.assertEqual(pickup.price, Decimal('0.00'))
        cdek = DeliveryMethod.objects.get(code=DeliveryMethod.CDEK, is_active=True)
        courier = DeliveryMethod.objects.get(code=DeliveryMethod.COURIER, is_active=True)
        yandex = DeliveryMethod.objects.get(code=DeliveryMethod.YANDEX, is_active=True)
        self.assertEqual(cdek.name, 'СДЭК')
        self.assertEqual(courier.name, 'Доставка курьером')
        self.assertEqual(yandex.name, 'Яндекс Доставка')
        self.assertEqual(yandex.price, Decimal('390.00'))
        self.assertTrue(yandex.requires_address)

    def test_cart_lists_cdek_and_courier_without_pickup(self):
        self.client.post(reverse('cart_add', args=[self.product.slug]), {'size': 'M', 'quantity': 1})
        response = self.client.get(reverse('cart'))
        self.assertEqual(
            [method.name for method in response.context['delivery_methods']],
            ['СДЭК', 'Доставка курьером', 'Яндекс Доставка'],
        )
        self.assertNotContains(response, 'Самовывоз')

    def test_brand_page_lists_its_products(self):
        response = self.client.get(reverse('brand_storefront', args=[self.brand.slug]))
        self.assertContains(response, self.product.title)
        self.assertContains(response, self.brand.name)


class SecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        brand = Brand.objects.create(name='Security brand', slug='security-brand')
        self.product = Product.objects.create(brand=brand, title='Security product', description='Test', price=1000)

    def tearDown(self):
        cache.clear()

    def test_staff_flag_alone_does_not_grant_management_access(self):
        staff = User.objects.create_user(username='limited_staff', password='SecurePass813!', is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse('product_create')).status_code, 403)
        self.assertEqual(self.client.get(reverse('dashboard')).status_code, 403)

    def test_model_image_validation_rejects_non_image(self):
        image = ProductImage(
            product=self.product,
            image=SimpleUploadedFile('fake.png', b'not an image', content_type='image/png'),
        )
        with self.assertRaises(ValidationError):
            image.full_clean()

    def test_model_image_validation_rejects_oversized_file(self):
        uploaded = sample_png()
        uploaded.size = 8 * 1024 * 1024 + 1
        image = ProductImage(product=self.product, image=uploaded)
        with self.assertRaises(ValidationError):
            image.full_clean()

    def test_csrf_is_required_for_cart_changes(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(reverse('cart_add', args=[self.product.slug]), {'size': 'M', 'quantity': 1})
        self.assertEqual(response.status_code, 403)

    def test_login_rate_limit(self):
        for _ in range(10):
            response = self.client.post(reverse('login'), {'username': 'nobody', 'password': 'wrong-password'})
            self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse('login'), {'username': 'nobody', 'password': 'wrong-password'})
        self.assertEqual(response.status_code, 429)

    @override_settings(ADMIN_CLOSED=True)
    def test_public_admin_is_not_found(self):
        staff = User.objects.create_superuser('closed_admin', 'closed@example.com', 'PassWithLength#178')
        self.client.force_login(staff)
        for path in ('/admin', '/admin/', '/admin/login/', '/admin/auth/user/'):
            self.assertEqual(self.client.get(path).status_code, 404)
        posted = self.client.post('/admin/login/', {'username': 'closed_admin', 'password': 'PassWithLength#178'})
        self.assertEqual(posted.status_code, 404)
        self.assertNotContains(posted, 'password', status_code=404)

    def test_admin_login_rate_limit(self):
        for _ in range(10):
            response = self.client.post('/admin/login/', {'username': 'nobody', 'password': 'wrong-password'})
            self.assertEqual(response.status_code, 200)
        response = self.client.post('/admin/login/', {'username': 'nobody', 'password': 'wrong-password'})
        self.assertEqual(response.status_code, 429)

    def test_registration_rate_limit(self):
        for _ in range(5):
            self.client.post(reverse('register'), {})
        self.assertEqual(self.client.post(reverse('register'), {}).status_code, 429)

    def test_checkout_rate_limit(self):
        for _ in range(10):
            self.client.post(reverse('checkout'), {})
        self.assertEqual(self.client.post(reverse('checkout'), {}).status_code, 429)

    def test_storefront_sets_content_security_policy(self):
        response = self.client.get(reverse('home'))
        self.assertIn("default-src 'self'", response['Content-Security-Policy'])
        self.assertFalse(self.client.get('/admin/login/').has_header('Content-Security-Policy'))


@override_settings(RATELIMIT_ENABLE=False)
class BrandAccountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = 'SecurePass813!'
        cls.brand = Brand.objects.create(name='FIRST BRAND', slug='first-brand')
        cls.other_brand = Brand.objects.create(name='OTHER BRAND', slug='other-brand')
        cls.manager_user = User.objects.create_user(username='brand_manager', password=cls.password)
        cls.manager = BrandManager.objects.create(user=cls.manager_user, brand=cls.brand, is_approved=True)
        cls.other_user = User.objects.create_user(username='other_manager', password=cls.password)
        BrandManager.objects.create(user=cls.other_user, brand=cls.other_brand, is_approved=True)
        cls.customer = User.objects.create_user(username='ordinary_customer', password=cls.password)
        cls.product = Product.objects.create(
            brand=cls.brand, title='Own product', description='Own description', price=Decimal('2000.00'),
        )
        cls.other_product = Product.objects.create(
            brand=cls.other_brand, title='Other product', description='Other description', price=Decimal('3000.00'),
        )

    def test_brand_registration_requires_admin_approval(self):
        brand_count = Brand.objects.count()
        response = self.client.post(reverse('brand_register'), {
            'username': 'new_brand_manager',
            'email': 'manager@example.com',
            'password1': 'AnotherSecurePass#831',
            'password2': 'AnotherSecurePass#831',
        })
        self.assertRedirects(response, reverse('account_email'))
        manager = BrandManager.objects.get(user__username='new_brand_manager')
        self.assertFalse(manager.is_approved)
        self.assertIsNone(manager.brand)
        self.assertIsNone(manager.user.profile.email_verified_at)
        self.assertEqual(Brand.objects.count(), brand_count)
        self.assertRedirects(self.client.get(reverse('brand_dashboard')), reverse('account_email'))
        self.assertRedirects(self.client.get(reverse('brand_create')), reverse('account_email'))
        from django.core import mail
        self.client.post(mail_path(mail.outbox[-1].body))
        manager.user.profile.refresh_from_db()
        self.assertIsNotNone(manager.user.profile.email_verified_at)
        self.assertEqual(self.client.get(reverse('brand_dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('brand_products')).status_code, 403)
        self.assertEqual(self.client.get(reverse('brand_create')).status_code, 403)
        self.assertEqual(self.client.get(reverse('brand_pending')).status_code, 200)

    def test_approved_manager_creates_only_one_brand(self):
        user = User.objects.create_user(username='approved_without_brand', password=self.password)
        manager = BrandManager.objects.create(user=user, is_approved=True)
        response = self.client.post(reverse('brand_login'), {
            'username': user.username, 'password': self.password,
        })
        self.assertRedirects(response, reverse('brand_create'))
        response = self.client.post(reverse('brand_create'), {
            'name': 'CREATED BRAND', 'description': 'Created after approval',
            'offers_cdek': 'on', 'offers_courier': 'on',
        })
        self.assertRedirects(response, reverse('brand_dashboard'))
        manager.refresh_from_db()
        self.assertEqual(manager.brand.name, 'CREATED BRAND')
        response = self.client.post(reverse('brand_create'), {
            'name': 'SECOND BRAND', 'description': 'Not allowed',
        })
        self.assertRedirects(response, reverse('brand_dashboard'))
        self.assertFalse(Brand.objects.filter(name='SECOND BRAND').exists())
        self.assertEqual(Brand.objects.filter(managers__user=user).count(), 1)

    def test_brand_can_have_multiple_managers(self):
        second_user = User.objects.create_user(username='second_brand_manager', password=self.password)
        BrandManager.objects.create(user=second_user, brand=self.brand, is_approved=True)
        self.assertEqual(self.brand.managers.count(), 2)
        self.client.force_login(second_user)
        response = self.client.get(reverse('brand_products'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.product.title)

    def test_manager_account_is_marked_in_user_admin(self):
        admin = User.objects.create_superuser(username='admin_marker', password=self.password, email='admin@example.com')
        self.client.force_login(admin)
        response = self.client.get('/admin/auth/user/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Менеджер')

    def test_brand_login_redirects_approved_and_pending_managers(self):
        response = self.client.post(reverse('brand_login'), {
            'username': self.manager_user.username, 'password': self.password,
        })
        self.assertRedirects(response, reverse('brand_dashboard'))
        self.client.logout()
        pending_user = User.objects.create_user(username='pending_manager', password=self.password)
        BrandManager.objects.create(user=pending_user, brand=self.brand)
        response = self.client.post(reverse('brand_login'), {
            'username': pending_user.username, 'password': self.password,
        })
        self.assertRedirects(response, reverse('brand_pending'))

    def test_customer_cannot_login_through_brand_form(self):
        response = self.client.post(reverse('brand_login'), {
            'username': self.customer.username, 'password': self.password,
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'не зарегистрирован как менеджер бренда')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_manager_creates_product_only_for_own_brand(self):
        self.client.force_login(self.manager_user)
        form_page = self.client.get(reverse('product_create'))
        self.assertNotIn('brand', form_page.context['form'].fields)
        self.assertNotIn('is_featured', form_page.context['form'].fields)
        response = self.client.post(reverse('product_create'), {
            'brand': self.other_brand.pk,
            'title': 'Manager product',
            'description': 'Created by manager',
            'price': '4500',
            'color': 'Чёрный',
            'is_available': 'on',
            'is_published': 'on',
            'is_featured': 'on',
            **variant_payload(),
        })
        product = Product.objects.get(title='Manager product')
        self.assertRedirects(response, product.get_absolute_url())
        self.assertEqual(product.brand, self.brand)
        self.assertFalse(product.is_featured)

    def test_product_form_chooses_carrier_and_disables_pickup_address(self):
        self.client.force_login(self.manager_user)
        page = self.client.get(reverse('product_create'))
        self.assertContains(page, '03 / Как отдать вещь')
        self.assertContains(page, 'name="offers_cdek"')
        self.assertContains(page, 'name="offers_yandex"')
        self.assertContains(page, 'name="offers_courier"')
        self.assertContains(page, 'name="offers_pickup"')
        self.assertNotContains(page, 'Добавить адрес самовывоза')
        missing = variant_payload()
        missing.pop('offers_cdek')
        missing.pop('offers_yandex')
        missing.pop('offers_courier')
        rejected = self.client.post(reverse('product_create'), {
            'title': 'Без службы',
            'description': 'Нет способа',
            'price': '4500',
            'color': 'Чёрный',
            **missing,
        })
        self.assertEqual(rejected.status_code, 200)
        self.assertFalse(Product.objects.filter(title='Без службы').exists())
        self.assertContains(rejected, 'Отметьте СДЭК')
        only_courier = variant_payload()
        only_courier.pop('offers_cdek')
        only_courier.pop('offers_yandex')
        saved = self.client.post(reverse('product_create'), {
            'title': 'Только курьер',
            'description': 'Доставка курьером',
            'price': '4500',
            'color': 'Чёрный',
            'is_published': 'on',
            **only_courier,
        })
        product = Product.objects.get(title='Только курьер')
        self.assertRedirects(saved, product.get_absolute_url())
        self.assertFalse(product.offers_cdek)
        self.assertFalse(product.offers_yandex)
        self.assertTrue(product.offers_courier)
        pickup_only = variant_payload()
        pickup_only.pop('offers_cdek')
        pickup_only.pop('offers_yandex')
        pickup_only.pop('offers_courier')
        pickup_only['offers_pickup'] = 'on'
        without_address = self.client.post(reverse('product_create'), {
            'title': 'Самовывоз без адреса',
            'description': 'Адреса мастерской нет',
            'price': '4500',
            'color': 'Чёрный',
            **pickup_only,
        })
        self.assertEqual(without_address.status_code, 200)
        self.assertFalse(Product.objects.filter(title='Самовывоз без адреса').exists())
        self.assertContains(without_address, 'адрес самовывоза')

    def test_manager_cannot_change_or_delete_other_brand_product(self):
        self.client.force_login(self.manager_user)
        self.assertEqual(self.client.get(reverse('product_edit', args=[self.other_product.slug])).status_code, 404)
        self.assertEqual(self.client.post(reverse('product_delete', args=[self.other_product.slug])).status_code, 404)
        self.other_product.soft_delete()
        self.assertEqual(self.client.post(reverse('product_restore', args=[self.other_product.slug])).status_code, 404)
        self.assertEqual(self.client.get(reverse('dashboard_products')).status_code, 403)

    def test_brand_product_list_contains_only_own_products(self):
        self.client.force_login(self.manager_user)
        response = self.client.get(reverse('brand_products'))
        self.assertContains(response, self.product.title)
        self.assertNotContains(response, self.other_product.title)
        self.assertContains(response, 'Цена и карточка')
        self.assertContains(response, 'Удалить')

    def test_manager_can_delete_and_restore_own_product(self):
        self.client.force_login(self.manager_user)
        response = self.client.post(reverse('product_delete', args=[self.product.slug]))
        self.assertRedirects(response, reverse('brand_products'))
        self.product.refresh_from_db()
        self.assertTrue(self.product.is_deleted)
        response = self.client.post(reverse('product_restore', args=[self.product.slug]))
        self.assertRedirects(response, reverse('product_edit', args=[self.product.slug]))
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_deleted)
        self.assertFalse(self.product.is_published)

    def test_brand_deletion_requires_manager_password(self):
        self.client.force_login(self.manager_user)
        response = self.client.post(reverse('brand_delete'), {
            'brand_name': self.brand.name,
            'password': 'WrongPassword#831',
        })
        self.assertEqual(response.status_code, 200)
        self.brand.refresh_from_db()
        self.assertFalse(self.brand.is_deleted)
        self.assertIsNone(self.brand.deletion_requested_at)

    def test_manager_requests_deletion_and_admin_confirms_it(self):
        self.client.force_login(self.manager_user)
        response = self.client.post(reverse('brand_delete'), {
            'brand_name': self.brand.name,
            'password': self.password,
        })
        self.assertRedirects(response, reverse('brand_dashboard'))
        self.brand.refresh_from_db()
        self.product.refresh_from_db()
        self.assertFalse(self.brand.is_deleted)
        self.assertTrue(self.brand.is_active)
        self.assertIsNotNone(self.brand.deletion_requested_at)
        self.assertEqual(self.brand.deletion_requested_by, self.manager_user)
        self.assertFalse(self.product.is_deleted)
        self.assertEqual(self.client.get(self.product.get_absolute_url()).status_code, 200)
        self.assertContains(self.client.get(reverse('brand_dashboard')), 'Заявка на удаление отправлена')
        admin = User.objects.create_superuser(username='delete_admin', password=self.password, email='delete-admin@example.com')
        self.client.force_login(admin)
        confirmed = self.client.post(reverse('admin:shop_brand_changelist'), {
            'action': 'confirm_brand_deletion',
            '_selected_action': [str(self.brand.pk)],
        }, follow=True)
        self.assertContains(confirmed, 'Брендов скрыто: 1')
        self.brand.refresh_from_db()
        self.product.refresh_from_db()
        self.assertTrue(self.brand.is_deleted)
        self.assertFalse(self.brand.is_active)
        self.assertTrue(self.product.is_deleted)
        self.client.force_login(self.manager_user)
        self.assertEqual(self.client.get(self.product.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.get(reverse('brand_products')).status_code, 403)
        self.assertEqual(self.client.get(reverse('brand_deleted')).status_code, 200)

    def test_admin_keeps_a_brand_without_a_deletion_request(self):
        admin = User.objects.create_superuser(username='keep_admin', password=self.password, email='keep-admin@example.com')
        self.client.force_login(admin)
        self.client.post(reverse('admin:shop_brand_changelist'), {
            'action': 'confirm_brand_deletion',
            '_selected_action': [str(self.other_brand.pk)],
        })
        self.other_brand.refresh_from_db()
        self.assertFalse(self.other_brand.is_deleted)
        self.client.force_login(self.manager_user)
        self.client.post(reverse('brand_delete'), {'brand_name': self.brand.name, 'password': self.password})
        self.client.force_login(admin)
        self.client.post(reverse('admin:shop_brand_changelist'), {
            'action': 'dismiss_brand_deletion',
            '_selected_action': [str(self.brand.pk)],
        })
        self.brand.refresh_from_db()
        self.assertIsNone(self.brand.deletion_requested_at)
        self.assertFalse(self.brand.is_deleted)

    def test_product_permission_does_not_unlock_other_brands(self):
        from django.contrib.auth.models import Permission
        permission = Permission.objects.get(codename='add_product', content_type__app_label='shop')
        self.manager_user.user_permissions.add(permission)
        self.client.force_login(self.manager_user)
        self.assertNotIn('brand', self.client.get(reverse('product_create')).context['form'].fields)
        self.client.post(reverse('product_create'), {
            'brand': self.other_brand.pk,
            'title': 'Scoped product',
            'description': 'Still own brand',
            'price': '4500',
            'color': 'Чёрный',
            'is_available': 'on',
            'is_published': 'on',
            **variant_payload(),
        })
        product = Product.objects.get(title='Scoped product')
        self.assertEqual(product.brand, self.brand)

    def test_manager_edits_brand_text_not_name(self):
        self.client.force_login(self.manager_user)
        response = self.client.post(reverse('brand_edit'), {
            'name': 'HIJACKED',
            'description': 'Новое описание мастерской',
            'size_chart': 'M — грудь 96–100',
            'offers_cdek': 'on',
            'offers_yandex': 'on',
            'offers_courier': 'on',
        })
        self.assertRedirects(response, reverse('brand_dashboard'))
        self.brand.refresh_from_db()
        self.assertEqual(self.brand.name, 'FIRST BRAND')
        self.assertTrue(self.brand.offers_yandex)
        self.assertEqual(self.brand.description, 'Новое описание мастерской')
        self.assertIn('96–100', self.brand.size_chart)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse('brand_edit')).status_code, 403)

    def test_collaboration_page_shows_centered_contact_links(self):
        response = self.client.get(reverse('info_collaboration'))
        self.assertContains(response, 'Если хотите присоединиться к команде NoName')
        self.assertContains(response, 'collab-center')
        self.assertContains(response, 'mailto:noname.shop@yandex.ru')
        self.assertContains(response, 'tg://resolve?domain=vadimKonshin')
        self.assertContains(response, '@vadimKonshin')
        self.assertNotContains(response, 'collab-void')
        self.assertContains(self.client.get(reverse('home')), reverse('info_collaboration'))

    def test_customer_message_stays_with_own_brand(self):
        self.customer.email = 'buyer@example.com'
        self.customer.save(update_fields=['email'])
        self.client.force_login(self.customer)
        response = self.client.post(reverse('brand_message', args=[self.brand.slug]), {
            'sender_name': 'Покупатель',
            'sender_email': 'thief@example.com',
            'body': 'Есть ли размер M на следующей неделе?',
            'product': self.other_product.slug,
        })
        self.assertRedirects(response, reverse('brand_storefront', args=[self.brand.slug]))
        note = BrandMessage.objects.get()
        self.assertEqual(note.brand, self.brand)
        self.assertEqual(note.sender_email, 'buyer@example.com')
        self.assertEqual(note.user, self.customer)
        self.assertIsNone(note.product)
        self.client.force_login(self.manager_user)
        inbox = self.client.get(reverse('brand_messages'))
        self.assertContains(inbox, 'Покупатель')
        self.assertContains(inbox, 'Новое')
        detail = self.client.get(reverse('brand_message_detail', args=[note.pk]))
        self.assertContains(detail, 'Есть ли размер M')
        self.assertContains(detail, 'buyer@example.com')
        note.refresh_from_db()
        self.assertIsNotNone(note.read_at)
        self.client.force_login(self.other_user)
        self.assertNotContains(self.client.get(reverse('brand_messages')), 'Покупатель')
        self.assertEqual(self.client.get(reverse('brand_message_detail', args=[note.pk])).status_code, 404)

    def test_guest_writes_about_product_and_html_is_escaped(self):
        response = self.client.get(self.product.get_absolute_url())
        self.assertContains(response, reverse('brand_message', args=[self.brand.slug]))
        response = self.client.post(reverse('brand_message', args=[self.brand.slug]), {
            'sender_name': 'Гость',
            'sender_email': 'guest@example.com',
            'body': 'Подскажите размер <script>alert(1)</script>',
            'product': self.product.slug,
        })
        self.assertRedirects(response, reverse('brand_storefront', args=[self.brand.slug]))
        note = BrandMessage.objects.get(sender_email='guest@example.com')
        self.assertEqual(note.product, self.product)
        self.assertIsNone(note.user)
        self.client.force_login(self.manager_user)
        detail = self.client.get(reverse('brand_message_detail', args=[note.pk]))
        self.assertContains(detail, '&lt;script&gt;')
        self.assertNotContains(detail, '<script>')
        self.assertEqual(self.client.post(reverse('brand_message', args=[self.brand.slug]), {
            'sender_name': 'Гость',
            'sender_email': 'guest@example.com',
            'body': 'коротко',
        }).status_code, 200)
        telegram_only = self.client.post(reverse('brand_message', args=[self.brand.slug]), {
            'sender_name': 'Гость',
            'sender_telegram': 'https://t.me/vadimKonshin',
            'body': 'Можно написать в Telegram вместо почты?',
        })
        self.assertRedirects(telegram_only, reverse('brand_storefront', args=[self.brand.slug]))
        note = BrandMessage.objects.get(sender_telegram='@vadimKonshin')
        self.assertEqual(note.sender_email, '')
        self.client.force_login(self.manager_user)
        detail = self.client.get(reverse('brand_message_detail', args=[note.pk]))
        self.assertContains(detail, '@vadimKonshin')
        self.assertNotContains(detail, 'Отправить ответ')
        neither = self.client.post(reverse('brand_message', args=[self.brand.slug]), {
            'sender_name': 'Гость',
            'body': 'Ни почты, ни Telegram здесь нет вообще.',
        })
        self.assertEqual(neither.status_code, 200)
        self.assertContains(neither, 'почту или Telegram')
        self.brand.is_active = False
        self.brand.save(update_fields=['is_active'])
        self.assertEqual(self.client.get(reverse('brand_message', args=[self.brand.slug])).status_code, 404)

    def test_manager_reply_is_mailed_once_and_not_sent_to_telegram(self):
        from django.core import mail
        from unittest.mock import patch
        self.manager_user.email = 'manager@example.com'
        self.manager_user.save(update_fields=['email'])
        note = BrandMessage.objects.create(
            brand=self.brand, sender_name='Покупатель', sender_email='buyer@example.com',
            body='Есть ли размер M на следующей неделе?',
        )
        self.client.force_login(self.manager_user)
        with patch('shop.telegram.urlopen') as urlopen:
            response = self.client.post(reverse('brand_message_detail', args=[note.pk]), {
                'reply': 'Размер M будет в пятницу. <script>',
            })
        self.assertRedirects(response, reverse('brand_message_detail', args=[note.pk]))
        urlopen.assert_not_called()
        self.assertEqual(len(mail.outbox), 1)
        letter = mail.outbox[0]
        self.assertEqual(letter.to, ['buyer@example.com'])
        self.assertEqual(letter.reply_to, ['manager@example.com'])
        self.assertIn('Размер M будет в пятницу', letter.body)
        html = letter.alternatives[0][0]
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script>', html)
        note.refresh_from_db()
        self.assertEqual(note.reply_body, 'Размер M будет в пятницу. <script>')
        self.assertEqual(note.replied_by, self.manager_user)
        self.client.post(reverse('brand_message_detail', args=[note.pk]), {'reply': 'Второе письмо'})
        self.assertEqual(len(mail.outbox), 1)
        detail = self.client.get(reverse('brand_message_detail', args=[note.pk]))
        self.assertContains(detail, 'Размер M будет в пятницу')
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.post(reverse('brand_message_detail', args=[note.pk]), {'reply': 'Чужой'}).status_code, 404)

    def test_failed_reply_is_not_stored(self):
        from unittest.mock import patch
        note = BrandMessage.objects.create(
            brand=self.brand, sender_name='Покупатель', sender_email='buyer@example.com', body='Когда будет размер?',
        )
        self.client.force_login(self.manager_user)
        with patch('shop.views.deliver_mail', side_effect=RuntimeError):
            response = self.client.post(reverse('brand_message_detail', args=[note.pk]), {'reply': 'Отвечу позже подробно'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Письмо не ушло')
        note.refresh_from_db()
        self.assertEqual(note.reply_body, '')
        self.assertIsNone(note.replied_at)
