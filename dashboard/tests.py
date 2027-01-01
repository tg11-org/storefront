import io
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from catalog.models import Product, ProductVariant, StorePage
from connectors.models import ChannelAccount, ExternalListing
from orders.models import Order
from pricing.models import Coupon, Promotion


class DashboardManagerTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(email='admin@example.com', password='StrongPass123!')
        self.client.login(email='admin@example.com', password='StrongPass123!')

    def test_superuser_sees_dashboard_link_in_base_nav(self):
        response = self.client.get(reverse('catalog:home'))

        self.assertContains(response, reverse('dashboard:manage'))
        self.assertContains(response, 'Dashboard')

    def test_product_create_creates_product_and_default_variant(self):
        response = self.client.post(
            reverse('dashboard:product_create'),
            {
                'product-name': 'TG11 Poster',
                'product-slug': 'tg11-poster',
                'product-short_description': 'Wall print',
                'product-description': 'A TG11 print.',
                'product-product_type': Product.ProductType.NATIVE,
                'product-default_source': Product.Source.INTERNAL,
                'product-is_active': 'on',
                'product-is_featured': 'on',
                'variant-title': 'Default',
                'variant-sku': 'POSTER-001',
                'variant-price': '18.00',
                'variant-compare_at_price': '',
                'variant-stock_quantity': '20',
                'variant-is_active': 'on',
            },
        )

        self.assertEqual(response.status_code, 302)
        product = Product.objects.get(slug='tg11-poster')
        self.assertTrue(product.is_featured)
        self.assertEqual(product.variants.get().sku, 'POSTER-001')
        self.assertTrue(product.variants.get().is_default)

    def test_page_create_links_products(self):
        product = Product.objects.create(name='Linked Tee', slug='linked-tee')

        response = self.client.post(
            reverse('dashboard:page_create'),
            {
                'title': 'Linked Drop',
                'slug': 'linked-drop',
                'summary': 'A small collection.',
                'body': 'Drop notes.',
                'products': [str(product.pk)],
                'is_published': 'on',
                'sort_order': '0',
            },
        )

        self.assertEqual(response.status_code, 302)
        page = StorePage.objects.get(slug='linked-drop')
        self.assertEqual(list(page.products.all()), [product])

    def test_channel_and_listing_create_flow(self):
        product = Product.objects.create(name='Pop Mug', slug='pop-mug', default_source=Product.Source.POPCUSTOMS)
        variant = ProductVariant.objects.create(product=product, title='Default', sku='MUG-001', price='14.00', stock_quantity=10, is_default=True)

        channel_response = self.client.post(
            reverse('dashboard:channel_create'),
            {
                'provider': ChannelAccount.Provider.POPCUSTOMS,
                'name': 'PopCustoms Main',
                'account_identifier': 'pop-main',
                'access_token': '',
                'refresh_token': '',
                'config_text': '{"sandbox": true}',
                'is_active': 'on',
                'sync_enabled': 'on',
            },
        )

        self.assertEqual(channel_response.status_code, 302)
        channel = ChannelAccount.objects.get(account_identifier='pop-main')
        self.assertEqual(channel.config, {'sandbox': True})

        listing_response = self.client.post(
            reverse('dashboard:listing_create'),
            {
                'channel_account': str(channel.pk),
                'product': str(product.pk),
                'variant': str(variant.pk),
                'external_listing_id': 'pop-listing-100',
                'external_product_id': 'pop-product-100',
                'external_variant_id': 'pop-variant-100',
                'listing_url': '',
            },
        )

        self.assertEqual(listing_response.status_code, 302)
        listing = ExternalListing.objects.get(external_listing_id='pop-listing-100')
        self.assertEqual(listing.provider, ChannelAccount.Provider.POPCUSTOMS)

    def test_product_form_shows_every_field(self):
        response = self.client.get(reverse('dashboard:product_create'))

        for form in (response.context['product_form'], response.context['variant_form']):
            for field in form:
                self.assertContains(response, f'name="{field.html_name}"', count=1)

    def test_fulfillment_status_is_sent_once(self):
        # A submit button with the same name sent an empty status after the chosen one.
        order = Order.objects.create(email='buyer@example.com')

        response = self.client.get(reverse('dashboard:order_fulfill', args=[order.number]))

        self.assertContains(response, 'name="fulfill-status"', count=1)


class ManagePageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(email='admin@example.com', password='StrongPass123!')
        self.client.force_login(self.user)
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = self.settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.product = Product.objects.create(name='Sample Hoodie', slug='sample-hoodie')
        self.small = ProductVariant.objects.create(product=self.product, title='Small', sku='S-1', price='20.00', stock_quantity=5, is_default=True)
        self.large = ProductVariant.objects.create(product=self.product, title='Large', sku='L-1', price='22.00', stock_quantity=5)

    def image(self, name='a.png'):
        data = io.BytesIO()
        Image.new('RGB', (4, 4)).save(data, 'PNG')
        return SimpleUploadedFile(name, data.getvalue(), 'image/png')

    def form_data(self, url, **changes):
        """What a browser would send back if the person only made these changes."""
        response = self.client.get(url)
        forms = []
        for name in ('form', 'variants', 'images'):
            item = response.context.get(name)
            if item is not None:
                forms += [item.management_form, *item.forms] if hasattr(item, 'management_form') else [item]
        data = {}
        for form in forms:
            for field in form:
                value = field.value()
                if getattr(field.field.widget, 'input_type', '') == 'file':
                    continue
                if value is None or value is False:
                    continue
                data[field.html_name] = field.field.widget.format_value(value) if hasattr(value, 'strftime') else value
        data.update(changes)
        return {key: value for key, value in data.items() if value is not None}

    def test_every_page_is_for_superusers_only(self):
        sale = Promotion.objects.create(name='Sale', promotion_type='percent_off', value=5)
        coupon = Coupon.objects.create(code='CODE')
        page = StorePage.objects.create(title='Drop', slug='drop')
        urls = [
            reverse('dashboard:products'), reverse('dashboard:product_edit', args=[self.product.pk]),
            reverse('dashboard:pages'), reverse('dashboard:page_edit', args=[page.pk]), reverse('dashboard:store_settings'),
            reverse('dashboard:discounts'), reverse('dashboard:coupon_create'), reverse('dashboard:coupon_edit', args=[coupon.pk]),
            reverse('dashboard:sale_create'), reverse('dashboard:sale_edit', args=[sale.pk]), reverse('dashboard:manage'),
        ]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.force_login(get_user_model().objects.create_user(email='staff@example.com', password='x', is_staff=True))
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302, url)
        self.assertEqual(self.client.post(reverse('dashboard:toggle', args=['product', self.product.pk]), {'state': 'off'}).status_code, 302)
        self.product.refresh_from_db()
        self.assertTrue(self.product.is_active)

    def test_saving_a_product_unchanged_changes_nothing(self):
        url = reverse('dashboard:product_edit', args=[self.product.pk])
        before = list(ProductVariant.objects.order_by('pk').values_list('pk', 'title', 'price', 'sku', 'is_default', 'size_label', 'sort_order'))
        self.assertRedirects(self.client.post(url, self.form_data(url)), url)
        after = list(ProductVariant.objects.order_by('pk').values_list('pk', 'title', 'price', 'sku', 'is_default', 'size_label', 'sort_order'))
        self.assertEqual(before, after)

    def test_edit_price_default_size_and_add_a_size(self):
        url = reverse('dashboard:product_edit', args=[self.product.pk])
        data = self.form_data(url, **{
            'name': 'Renamed', 'default_size': self.large.pk,
            'sizes-2-title': 'XL', 'sizes-2-sku': 'XL-1', 'sizes-2-price': '25.00', 'sizes-2-stock_quantity': '3',
        })
        index = next(i for i in range(2) if str(data[f'sizes-{i}-id']) == str(self.small.pk))
        data[f'sizes-{index}-price'] = '18.50'
        self.assertRedirects(self.client.post(url, data), url)
        self.small.refresh_from_db(); self.large.refresh_from_db(); self.product.refresh_from_db()
        self.assertEqual(self.product.name, 'Renamed')
        self.assertEqual(str(self.small.price), '18.50')
        self.assertFalse(self.small.is_default)
        self.assertTrue(self.large.is_default)
        self.assertTrue(self.product.variants.filter(sku='XL-1').exists())

    def test_price_below_the_supplier_floor_is_reported(self):
        self.product.default_source = Product.Source.POPCUSTOMS
        self.product.save()
        ProductVariant.objects.filter(pk=self.small.pk).update(supplier_price='18.00', price='40.00')
        url = reverse('dashboard:product_edit', args=[self.product.pk])
        data = self.form_data(url)
        index = next(i for i in range(2) if str(data[f'sizes-{i}-id']) == str(self.small.pk))
        data[f'sizes-{index}-price'] = '1.00'
        self.assertContains(self.client.post(url, data, follow=True), 'Raised to the lowest price allowed')

    def test_pictures_can_be_added_and_removed_up_to_ten(self):
        url = reverse('dashboard:product_edit', args=[self.product.pk])
        self.client.post(url, self.form_data(url, new_images=[self.image('a.png'), self.image('b.png')]))
        self.assertEqual(self.product.images.count(), 2)
        response = self.client.post(url, self.form_data(url, new_images=[self.image() for _ in range(9)]))
        self.assertContains(response, 'The most is 10')
        self.assertEqual(self.product.images.count(), 2)
        self.client.post(url, self.form_data(url, **{'images-0-DELETE': 'on', 'new_images': [self.image() for _ in range(9)]}))
        self.assertEqual(self.product.images.count(), 10)
        response = self.client.post(url, self.form_data(url, new_images=[SimpleUploadedFile('x.png', b'not a picture')]))
        self.assertContains(response, 'Nothing was saved yet')

    def test_hidden_sizes_and_products_are_not_shown_to_shoppers(self):
        page = StorePage.objects.create(title='Drop', slug='drop', is_published=True)
        page.products.add(self.product)
        ProductVariant.objects.filter(pk=self.large.pk).update(is_active=False)
        response = self.client.get(self.product.get_absolute_url())
        self.assertContains(response, f'value="{self.small.pk}"')
        self.assertNotContains(response, f'value="{self.large.pk}"')
        self.assertContains(self.client.get(page.get_absolute_url()), self.product.get_absolute_url())
        self.client.post(reverse('dashboard:toggle', args=['product', self.product.pk]), {'state': 'off'})
        self.assertNotContains(self.client.get(page.get_absolute_url()), self.product.get_absolute_url())

    def test_page_edit_and_picture_removal(self):
        page = StorePage.objects.create(title='Drop', slug='drop', hero_image=self.image())
        url = reverse('dashboard:page_edit', args=[page.pk])
        self.client.post(url, self.form_data(url, title='New drop', products=[self.product.pk], is_published='on', remove_image='on'))
        page.refresh_from_db()
        self.assertEqual((page.title, page.is_published, bool(page.hero_image), page.products.count()), ('New drop', True, False, 1))

    def test_store_settings(self):
        url = reverse('dashboard:store_settings')
        self.client.post(url, self.form_data(url, motd='Hello shoppers', free_shipping_threshold='0'))
        self.assertContains(self.client.get(reverse('catalog:home')), 'Hello shoppers')
        self.assertContains(self.client.post(url, self.form_data(url, order_prefix='A/B')), 'Use only letters')
        self.assertContains(self.client.post(url, self.form_data(url, free_shipping_threshold='-1')), 'Use 0 or more')

    def test_coupon_create_edit_and_checks(self):
        new = reverse('dashboard:coupon_create')
        self.assertRedirects(self.client.post(new, self.form_data(new, code='save15', promotion_type='percent_off', value='15', min_subtotal='20')), reverse('dashboard:discounts'))
        coupon = Coupon.objects.get(code='SAVE15')
        self.assertEqual(coupon.promotions.get().value, 15)
        url = reverse('dashboard:coupon_edit', args=[coupon.pk])
        self.client.post(url, self.form_data(url, value='25'))
        self.assertEqual(coupon.promotions.get().value, 25)
        self.assertEqual(Promotion.objects.count(), 1)
        self.assertContains(self.client.post(url, self.form_data(url, value='125')), 'cannot be above 100')
        self.assertContains(self.client.post(new, self.form_data(new, code='Save15', promotion_type='percent_off', value='5')), 'already exists')
        self.assertContains(self.client.post(new, self.form_data(new, code='D', promotion_type='percent_off', value='5', starts_at='2027-02-02T10:00', ends_at='2027-02-01T10:00')), 'must be after the start')

    def test_shared_coupon_discount_is_left_alone(self):
        promotion = Promotion.objects.create(name='Shared', promotion_type='percent_off', value=10)
        first, second = Coupon.objects.create(code='ONE'), Coupon.objects.create(code='TWO')
        first.promotions.add(promotion); second.promotions.add(promotion)
        url = reverse('dashboard:coupon_edit', args=[first.pk])
        self.assertContains(self.client.get(url), 'full admin')
        self.client.post(url, self.form_data(url, value='50', max_total_uses='3'))
        promotion.refresh_from_db(); first.refresh_from_db()
        self.assertEqual((promotion.value, first.max_total_uses), (10, 3))

    def test_sale_scope_and_toggle(self):
        new = reverse('dashboard:sale_create')
        data = self.form_data(new, name='Hoodie week', promotion_type='percent_off', value='10', applies_to='products')
        self.assertContains(self.client.post(new, data), 'Choose at least one')
        self.client.post(new, {**data, 'products': [self.product.pk]})
        sale = Promotion.objects.get()
        self.assertEqual(list(sale.scopes.get().products.all()), [self.product])
        self.client.post(reverse('dashboard:toggle', args=['sale', sale.pk]), {'state': 'off'})
        sale.refresh_from_db()
        self.assertFalse(sale.active)
        self.assertContains(self.client.get(reverse('dashboard:discounts')), 'Off')

    def test_sale_type_this_page_cannot_show_is_kept(self):
        sale = Promotion.objects.create(name='Old sale', promotion_type=Promotion.PromotionType.SALE_PRICE, value='150.00')
        url = reverse('dashboard:sale_edit', args=[sale.pk])
        self.assertContains(self.client.get(url), 'full admin')
        self.assertRedirects(self.client.post(url, self.form_data(url, name='Renamed', applies_to='everything')), reverse('dashboard:discounts'))
        # Even if a browser sends the fields anyway.
        self.client.post(url, self.form_data(url, promotion_type='percent_off', value='5', applies_to='everything'))
        sale.refresh_from_db()
        self.assertEqual((sale.name, sale.promotion_type, sale.value), ('Renamed', Promotion.PromotionType.SALE_PRICE, 150))
