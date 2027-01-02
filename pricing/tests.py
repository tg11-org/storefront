from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from cart.models import Cart, CartItem
from catalog.models import Product, ProductVariant, StorePage, StoreSettings
from orders.models import Order

from .models import Coupon, Promotion, PromotionScope, ShippingMethod, ShippingRateRule, ShippingWebhookEvent, ShippingZone
from .adapters import EasyPostAdapter, ShippoAdapter
from .services import calculate_cart_totals, quote_shipping_methods, scope_matches
from .tax import stripe_tax_calculation


class PricingScopeTests(TestCase):
    def setUp(self):
        self.product = Product.objects.create(name='Scope Tee', slug='scope-tee')
        self.variant = ProductVariant.objects.create(product=self.product, title='Default', sku='SCOPE-001', price='20.00', stock_quantity=10)
        self.cart = Cart.objects.create()
        self.item = CartItem.objects.create(cart=self.cart, product=self.product, variant=self.variant, quantity=1)
        self.promotion = Promotion.objects.create(name='Scoped sale', promotion_type=Promotion.PromotionType.PERCENT_OFF, value='10.00')

    def test_scope_matches_global_product_sku_and_page(self):
        page = StorePage.objects.create(title='Drop', slug='drop', is_published=True)
        page.products.add(self.product)

        self.assertTrue(scope_matches(PromotionScope.objects.create(promotion=self.promotion, scope_type=PromotionScope.ScopeType.GLOBAL), self.item))
        self.assertTrue(scope_matches(PromotionScope.objects.create(promotion=self.promotion, scope_type=PromotionScope.ScopeType.PRODUCT, product=self.product), self.item))
        self.assertTrue(scope_matches(PromotionScope.objects.create(promotion=self.promotion, scope_type=PromotionScope.ScopeType.SKUS, skus='NOPE,SCOPE-001'), self.item))
        self.assertTrue(scope_matches(PromotionScope.objects.create(promotion=self.promotion, scope_type=PromotionScope.ScopeType.PAGE, page=page), self.item))

    def test_coupon_validation_and_discount_total(self):
        user = get_user_model().objects.create_user(email='buyer@example.com', password='StrongPass123!')
        self.promotion.scopes.create(scope_type=PromotionScope.ScopeType.GLOBAL)
        coupon = Coupon.objects.create(code='save10', min_subtotal='10.00')
        coupon.promotions.add(self.promotion)

        totals = calculate_cart_totals(self.cart, customer=user, coupon_code='save10')

        self.assertEqual(totals.coupon, coupon)
        self.assertEqual(totals.discount_total, Decimal('2.00'))
        self.assertEqual(totals.grand_total, Decimal('18.00'))

    def test_coupon_promotion_needs_its_code(self):
        coupon = Coupon.objects.create(code='SAVE10', min_subtotal='10.00')
        coupon.promotions.add(self.promotion)

        self.assertEqual(calculate_cart_totals(self.cart).discount_total, 0)
        self.assertGreater(calculate_cart_totals(self.cart, coupon_code='SAVE10').discount_total, 0)

        coupon.active = False
        coupon.save()
        self.assertEqual(calculate_cart_totals(self.cart).discount_total, 0)
        self.assertEqual(calculate_cart_totals(self.cart, coupon_code='SAVE10').discount_total, 0)

    def test_sale_without_a_coupon_applies_to_everyone(self):
        self.assertGreater(calculate_cart_totals(self.cart).discount_total, 0)

    def test_rejected_coupon_is_reported(self):
        Coupon.objects.create(code='HIGH', min_subtotal='100.00')

        totals = calculate_cart_totals(self.cart, coupon_code='HIGH')

        self.assertEqual(totals.discount_total, Decimal('0.00'))
        self.assertEqual(totals.applied_rules[0].kind, 'coupon_rejected')


class ShippingQuoteTests(TestCase):
    def setUp(self):
        self.product = Product.objects.create(name='Ship Mug', slug='ship-mug')
        self.variant = ProductVariant.objects.create(
            product=self.product,
            title='Default',
            sku='SHIP-001',
            price='30.00',
            stock_quantity=10,
            weight_oz='12.00',
        )
        self.cart = Cart.objects.create()
        CartItem.objects.create(cart=self.cart, product=self.product, variant=self.variant, quantity=2)
        self.method = ShippingMethod.objects.create(name='Standard', carrier=ShippingMethod.Carrier.CUSTOM)
        self.domestic = ShippingZone.objects.create(name='US', countries='US')
        self.international = ShippingZone.objects.create(name='Worldwide', countries='*', unavailable_countries='US')
        ShippingRateRule.objects.create(zone=self.domestic, method=self.method, amount='6.95', fallback=True)
        ShippingRateRule.objects.create(zone=self.international, method=self.method, amount='24.95', fallback=True)

    def test_domestic_and_international_quotes_use_matching_zone(self):
        domestic_quotes = quote_shipping_methods({'country': 'US'}, self.cart)
        international_quotes = quote_shipping_methods({'country': 'CA'}, self.cart)

        self.assertEqual(domestic_quotes[0].amount, Decimal('6.95'))
        self.assertEqual(international_quotes[0].amount, Decimal('24.95'))

    def test_shipping_quote_is_included_in_totals(self):
        totals = calculate_cart_totals(self.cart, shipping_address={'country': 'US'})

        self.assertEqual(totals.shipping_total, Decimal('6.95'))
        self.assertEqual(totals.grand_total, Decimal('66.95'))

    def test_emergency_fallback_returns_quote_when_no_rules_match(self):
        ShippingRateRule.objects.all().delete()

        quotes = quote_shipping_methods({'country': 'US'}, self.cart)

        self.assertEqual(quotes[0].quote_id, 'emergency:domestic')
        self.assertEqual(quotes[0].amount, Decimal('6.95'))

    @override_settings(
        POPCUSTOMS_FALLBACK_DOMESTIC_SHIPPING_AMOUNT='0.00',
        POPCUSTOMS_FALLBACK_DOMESTIC_MIN_DAYS=7,
        POPCUSTOMS_FALLBACK_DOMESTIC_MAX_DAYS=21,
        POPCUSTOMS_FALLBACK_DOMESTIC_EXPRESS_AMOUNT='12.95',
        POPCUSTOMS_FALLBACK_DOMESTIC_EXPRESS_MIN_DAYS=3,
        POPCUSTOMS_FALLBACK_DOMESTIC_EXPRESS_MAX_DAYS=7,
        ENABLE_POPCUSTOMS_EXPRESS=True,
    )
    def test_popcustoms_fallback_quote_overrides_generic_fallback_window(self):
        self.product.default_source = Product.Source.POPCUSTOMS
        self.product.product_type = Product.ProductType.EXTERNAL
        self.product.save(update_fields=['default_source', 'product_type', 'updated_at'])

        quotes = quote_shipping_methods({'country': 'US'}, self.cart)

        self.assertEqual(len(quotes), 2)
        standard = quotes[0]
        express = quotes[1]

        self.assertEqual(standard.carrier, 'PopCustoms')
        self.assertEqual(standard.method_name, 'Free standard')
        self.assertEqual(standard.amount, Decimal('0.00'))
        self.assertEqual(standard.estimated_min_days, 7)
        self.assertEqual(standard.estimated_max_days, 21)
        self.assertIn('Estimated 1\u20133 weeks depending on current production queue.', standard.messages)

        self.assertEqual(express.carrier, 'PopCustoms')
        self.assertEqual(express.method_name, 'Express')
        self.assertEqual(express.amount, Decimal('12.95'))
        self.assertEqual(express.estimated_min_days, 3)
        self.assertEqual(express.estimated_max_days, 7)

    @override_settings(
        POPCUSTOMS_FALLBACK_DOMESTIC_SHIPPING_AMOUNT='0.00',
        POPCUSTOMS_FALLBACK_DOMESTIC_MIN_DAYS=7,
        POPCUSTOMS_FALLBACK_DOMESTIC_MAX_DAYS=21,
        POPCUSTOMS_FALLBACK_DOMESTIC_EXPRESS_AMOUNT='',
    )
    def test_popcustoms_fallback_standard_only_when_express_not_configured(self):
        self.product.default_source = Product.Source.POPCUSTOMS
        self.product.product_type = Product.ProductType.EXTERNAL
        self.product.save(update_fields=['default_source', 'product_type', 'updated_at'])

        quotes = quote_shipping_methods({'country': 'US'}, self.cart)

        self.assertEqual(len(quotes), 1)
        self.assertEqual(quotes[0].quote_id, 'emergency:external:popcustoms:standard')
        self.assertEqual(quotes[0].amount, Decimal('0.00'))

    @override_settings(
        POPCUSTOMS_FALLBACK_DOMESTIC_SHIPPING_AMOUNT='2.00',
        POPCUSTOMS_FALLBACK_DOMESTIC_MIN_DAYS=7,
        POPCUSTOMS_FALLBACK_DOMESTIC_MAX_DAYS=21,
        POPCUSTOMS_FALLBACK_DOMESTIC_EXPRESS_AMOUNT='30.00',
        POPCUSTOMS_FALLBACK_DOMESTIC_EXPRESS_MIN_DAYS=7,
        POPCUSTOMS_FALLBACK_DOMESTIC_EXPRESS_MAX_DAYS=14,
        ENABLE_POPCUSTOMS_EXPRESS=False,
    )
    def test_popcustoms_express_is_suppressed_when_disabled(self):
        """Express stays off the storefront even while its amounts are configured."""
        self.product.default_source = Product.Source.POPCUSTOMS
        self.product.product_type = Product.ProductType.EXTERNAL
        self.product.save(update_fields=['default_source', 'product_type', 'updated_at'])

        quotes = quote_shipping_methods({'country': 'US'}, self.cart)

        self.assertEqual(len(quotes), 1)
        self.assertEqual(quotes[0].quote_id, 'emergency:external:popcustoms:standard')
        self.assertNotIn('express', [quote.quote_id.rsplit(':', 1)[-1] for quote in quotes])


class FreeShippingThresholdTests(TestCase):
    def setUp(self):
        self.product = Product.objects.create(name='Threshold Hoodie', slug='threshold-hoodie')
        self.variant = ProductVariant.objects.create(
            product=self.product,
            title='Default',
            sku='THRESH-001',
            price='30.00',
            stock_quantity=50,
            weight_oz='20.00',
        )
        self.cart = Cart.objects.create()
        self.item = CartItem.objects.create(cart=self.cart, product=self.product, variant=self.variant, quantity=1)
        self.method = ShippingMethod.objects.create(name='Standard', carrier=ShippingMethod.Carrier.CUSTOM)
        self.zone = ShippingZone.objects.create(name='US', countries='US')
        ShippingRateRule.objects.create(zone=self.zone, method=self.method, amount='6.95', fallback=True)

        settings_obj = StoreSettings.current()
        settings_obj.free_shipping_threshold = Decimal('100.00')
        settings_obj.save(update_fields=['free_shipping_threshold'])

    def _set_quantity(self, quantity):
        self.item.quantity = quantity
        self.item.save(update_fields=['quantity'])

    def test_shipping_is_charged_below_threshold(self):
        self._set_quantity(3)  # 90.00

        totals = calculate_cart_totals(self.cart, shipping_address={'country': 'US'})

        self.assertEqual(totals.subtotal, Decimal('90.00'))
        self.assertEqual(totals.shipping_total, Decimal('6.95'))

    def test_shipping_is_waived_at_threshold(self):
        self._set_quantity(4)  # 120.00

        totals = calculate_cart_totals(self.cart, shipping_address={'country': 'US'})

        self.assertEqual(totals.subtotal, Decimal('120.00'))
        self.assertEqual(totals.shipping_total, Decimal('0.00'))
        self.assertEqual(totals.grand_total, Decimal('120.00'))
        self.assertIn(
            'free_shipping_threshold',
            [rule.code for rule in totals.applied_rules],
        )

    def test_threshold_uses_subtotal_after_discounts(self):
        self._set_quantity(4)  # 120.00 before a 25% discount -> 90.00
        promotion = Promotion.objects.create(
            name='Quarter off',
            promotion_type=Promotion.PromotionType.PERCENT_OFF,
            value='25.00',
        )
        PromotionScope.objects.create(promotion=promotion, scope_type=PromotionScope.ScopeType.GLOBAL)

        totals = calculate_cart_totals(self.cart, shipping_address={'country': 'US'})

        self.assertEqual(totals.discount_total, Decimal('30.00'))
        self.assertEqual(totals.shipping_total, Decimal('6.95'))

    def test_threshold_of_zero_disables_the_waiver(self):
        settings_obj = StoreSettings.current()
        settings_obj.free_shipping_threshold = Decimal('0.00')
        settings_obj.save(update_fields=['free_shipping_threshold'])
        self._set_quantity(10)  # 300.00

        totals = calculate_cart_totals(self.cart, shipping_address={'country': 'US'})

        self.assertEqual(totals.shipping_total, Decimal('6.95'))


class LiveShippingAdapterTests(TestCase):
    @override_settings(EASYPOST_API_KEY='ez_test_key', EASYPOST_API_URL='https://api.easypost.test', STRIPE_CURRENCY='usd')
    @patch('pricing.adapters._post_json')
    def test_easypost_adapter_parses_rates(self, mock_post_json):
        mock_post_json.return_value = {
            'id': 'shp_123',
            'rates': [{'id': 'rate_123', 'carrier': 'USPS', 'service': 'Priority', 'rate': '7.42', 'currency': 'USD', 'delivery_days': 2}],
        }
        product = Product.objects.create(name='Live Tee', slug='live-tee')
        variant = ProductVariant.objects.create(product=product, title='Default', sku='LIVE-001', price='20.00', stock_quantity=2, weight_oz='8.00')
        cart = Cart.objects.create()
        item = CartItem.objects.create(cart=cart, product=product, variant=variant, quantity=1)

        rates = EasyPostAdapter().quote({'country': 'US', 'postal_code': '10001'}, [item])

        self.assertEqual(rates[0].provider, 'easypost')
        self.assertEqual(rates[0].amount, Decimal('7.42'))
        self.assertEqual(rates[0].external_rate_id, 'rate_123')

    @override_settings(SHIPPO_API_TOKEN='shippo_test_key', SHIPPO_API_URL='https://api.goshippo.test', STRIPE_CURRENCY='usd')
    @patch('pricing.adapters._post_json')
    def test_shippo_adapter_parses_rates(self, mock_post_json):
        mock_post_json.return_value = {
            'object_id': 'shippo_shipment',
            'rates': [{'object_id': 'shippo_rate', 'provider': 'UPS', 'servicelevel': {'name': 'Ground'}, 'amount': '9.15', 'currency': 'USD', 'estimated_days': 4}],
        }
        product = Product.objects.create(name='Live Mug', slug='live-mug')
        variant = ProductVariant.objects.create(product=product, title='Default', sku='LIVE-002', price='20.00', stock_quantity=2, weight_oz='8.00')
        cart = Cart.objects.create()
        item = CartItem.objects.create(cart=cart, product=product, variant=variant, quantity=1)

        rates = ShippoAdapter().quote({'country': 'US', 'postal_code': '10001'}, [item])

        self.assertEqual(rates[0].provider, 'shippo')
        self.assertEqual(rates[0].amount, Decimal('9.15'))
        self.assertEqual(rates[0].external_rate_id, 'shippo_rate')


class StripeTaxTests(TestCase):
    @override_settings(STRIPE_TAX_ENABLED=True, STRIPE_SECRET_KEY='sk_test_realish_value', STRIPE_CURRENCY='usd')
    @patch('pricing.tax.get_stripe_client')
    def test_stripe_tax_calculation_returns_tax_snapshot(self, mock_get_stripe_client):
        product = Product.objects.create(name='Tax Tee', slug='tax-tee')
        variant = ProductVariant.objects.create(product=product, title='Default', sku='TAX-001', price='20.00', stock_quantity=2)
        cart = Cart.objects.create()
        item = CartItem.objects.create(cart=cart, product=product, variant=variant, quantity=1)
        client = Mock()
        client.tax.Calculation.create.return_value = SimpleNamespace(
            id='taxcalc_123',
            amount_total=2270,
            tax_amount_exclusive=270,
            tax_amount_inclusive=0,
            tax_breakdown=[],
        )
        mock_get_stripe_client.return_value = client

        tax_total, snapshot = stripe_tax_calculation([item], Decimal('20.00'), Decimal('5.00'), {'country': 'US', 'postal_code': '10001'})

        self.assertEqual(tax_total, Decimal('2.70'))
        self.assertEqual(snapshot['calculation_id'], 'taxcalc_123')

    @override_settings(
        STRIPE_TAX_ENABLED=True,
        STRIPE_SECRET_KEY='sk_test_realish_value',
        STRIPE_CURRENCY='usd',
        SHIP_FROM_LINE1='715 River Oaks Ln',
        SHIP_FROM_CITY='Merritt Island',
        SHIP_FROM_STATE='FL',
        SHIP_FROM_POSTAL_CODE='32953',
        SHIP_FROM_COUNTRY='US',
    )
    @patch('pricing.tax.get_stripe_client')
    def test_stripe_tax_calculation_sends_ship_from_details(self, mock_get_stripe_client):
        product = Product.objects.create(name='Tax Hat', slug='tax-hat')
        variant = ProductVariant.objects.create(product=product, title='Default', sku='TAX-HAT', price='20.00', stock_quantity=2)
        cart = Cart.objects.create()
        item = CartItem.objects.create(cart=cart, product=product, variant=variant, quantity=1)
        client = Mock()
        client.tax.Calculation.create.return_value = SimpleNamespace(
            id='taxcalc_ship_from',
            amount_total=2140,
            tax_amount_exclusive=140,
            tax_amount_inclusive=0,
            tax_breakdown=[],
        )
        mock_get_stripe_client.return_value = client

        stripe_tax_calculation([item], Decimal('20.00'), Decimal('0.00'), {'country': 'US', 'postal_code': '10001'})

        _, kwargs = client.tax.Calculation.create.call_args
        self.assertEqual(kwargs['ship_from_details']['address']['state'], 'FL')

    @override_settings(STRIPE_TAX_ENABLED=True, STRIPE_SECRET_KEY='sk_test_realish_value', STRIPE_CURRENCY='usd')
    @patch('pricing.tax.get_stripe_client')
    def test_stripe_tax_snapshot_is_json_serializable(self, mock_get_stripe_client):
        product = Product.objects.create(name='Tax Mug', slug='tax-mug')
        variant = ProductVariant.objects.create(product=product, title='Default', sku='TAX-MUG', price='15.00', stock_quantity=2)
        cart = Cart.objects.create()
        item = CartItem.objects.create(cart=cart, product=product, variant=variant, quantity=1)

        class StripeLikeObject:
            def to_dict_recursive(self):
                return {'jurisdiction': {'country': 'US'}, 'amount': 105}

        client = Mock()
        client.tax.Calculation.create.return_value = SimpleNamespace(
            id='taxcalc_456',
            amount_total=1605,
            tax_amount_exclusive=105,
            tax_amount_inclusive=0,
            tax_breakdown=[StripeLikeObject()],
        )
        mock_get_stripe_client.return_value = client

        _tax_total, snapshot = stripe_tax_calculation([item], Decimal('15.00'), Decimal('0.00'), {'country': 'US', 'postal_code': '10001'})

        self.assertEqual(snapshot['tax_breakdown'][0]['jurisdiction']['country'], 'US')

    @override_settings(STRIPE_TAX_ENABLED=True, STRIPE_SECRET_KEY='sk_test_realish_value', STRIPE_CURRENCY='usd')
    @patch('pricing.tax.get_stripe_client')
    def test_stripe_tax_snapshot_serializes_plain_stripe_like_objects(self, mock_get_stripe_client):
        product = Product.objects.create(name='Tax Sticker', slug='tax-sticker')
        variant = ProductVariant.objects.create(product=product, title='Default', sku='TAX-STICKER', price='4.00', stock_quantity=2)
        cart = Cart.objects.create()
        item = CartItem.objects.create(cart=cart, product=product, variant=variant, quantity=1)

        class TaxBreakdownLike:
            def __init__(self):
                self.amount = 29
                self.jurisdiction = {'country': 'US'}

        client = Mock()
        client.tax.Calculation.create.return_value = SimpleNamespace(
            id='taxcalc_789',
            amount_total=429,
            tax_amount_exclusive=29,
            tax_amount_inclusive=0,
            tax_breakdown=[TaxBreakdownLike()],
        )
        mock_get_stripe_client.return_value = client

        _tax_total, snapshot = stripe_tax_calculation([item], Decimal('4.00'), Decimal('0.00'), {'country': 'US', 'postal_code': '10001'})

        self.assertEqual(snapshot['tax_breakdown'][0]['amount'], 29)


class ShippingWebhookTests(TestCase):
    def test_shippo_webhook_records_tracking_update(self):
        user = get_user_model().objects.create_user(email='buyer@example.com', password='StrongPass123!')
        order = Order.objects.create(user=user, email=user.email, status=Order.Status.PAID)
        payload = {
            'event': 'track_updated',
            'data': {
                'metadata': order.number,
                'tracking_number': '1Z999',
                'carrier': 'ups',
                'tracking_status': 'in_transit',
            },
        }

        response = self.client.post(reverse('pricing:shippo_webhook'), data=payload, content_type='application/json')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(ShippingWebhookEvent.objects.get().processed)
        update = order.fulfillment_updates.get()
        self.assertEqual(update.tracking_number, '1Z999')
        self.assertEqual(update.status, Order.FulfillmentStatus.SHIPPED)

    @override_settings(EASYPOST_WEBHOOK_SECRET='secret')
    def test_easypost_webhook_rejects_bad_secret(self):
        response = self.client.post(reverse('pricing:easypost_webhook'), data={'id': 'evt_1'}, content_type='application/json')

        self.assertEqual(response.status_code, 403)
