import base64
import hashlib
import hmac
import json
from io import StringIO
from unittest.mock import Mock, patch

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.test import TestCase

from catalog.models import Product, ProductVariant
from orders.models import Order, OrderItem

from .models import ChannelAccount, ExternalListing, SyncJob
from .etsy import EtsyConnector
from .popcustoms import CHECK_SKU, PopCustomsConnector, PopCustomsError
from .services import import_channel_listings, process_fulfillment_job, process_pending_fulfillment_jobs, queue_external_fulfillment_for_order


class ExternalFulfillmentQueueTests(TestCase):
    def test_paid_external_order_creates_idempotent_submit_job(self):
        product = Product.objects.create(name='Pop Hoodie', slug='pop-hoodie', default_source=Product.Source.POPCUSTOMS)
        variant = ProductVariant.objects.create(product=product, title='XL', sku='HOOD-XL', price='55.00', stock_quantity=3, is_default=True)
        ChannelAccount.objects.create(provider=ChannelAccount.Provider.POPCUSTOMS, name='PopCustoms', account_identifier='pop-1')
        ExternalListing.objects.create(
            provider=ChannelAccount.Provider.POPCUSTOMS,
            channel_account=ChannelAccount.objects.get(account_identifier='pop-1'),
            product=product,
            variant=variant,
            external_listing_id='pop-listing-1',
            external_product_id='pop-product-1',
            external_variant_id='pop-variant-1',
        )
        order = Order.objects.create(
            email='buyer@example.com',
            status=Order.Status.PAID,
            source=Order.Source.POPCUSTOMS,
            shipping_address={'line1': '123 Market St'},
            grand_total='55.00',
        )
        OrderItem.objects.create(order=order, product=product, variant=variant, title=product.name, sku=variant.sku, quantity=1, unit_price='55.00', source=Order.Source.POPCUSTOMS, custom_request='Gift wrap')

        jobs = queue_external_fulfillment_for_order(order)
        queue_external_fulfillment_for_order(order)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(SyncJob.objects.count(), 1)
        job = SyncJob.objects.get()
        self.assertEqual(job.status, SyncJob.Status.PENDING)
        self.assertEqual(job.payload['items'][0]['external_listing_id'], 'pop-listing-1')
        self.assertEqual(job.payload['items'][0]['custom_request'], 'Gift wrap')
        order.refresh_from_db()
        self.assertEqual(order.fulfillment_status, Order.FulfillmentStatus.QUEUED)


@override_settings(
    POPCUSTOMS_API_KEY='test-pop-key',
    POPCUSTOMS_ORDERS_ENDPOINT='https://i.popcustoms.com/stores/1/webhooks/orders?platform=General',
)
@patch('connectors.popcustoms.requests.post')
class PopCustomsOrderTests(TestCase):
    def setUp(self):
        self.channel = ChannelAccount.objects.create(provider=ChannelAccount.Provider.POPCUSTOMS, name='PopCustoms', account_identifier='TG11')
        self.order = Order.objects.create(
            email='buyer@example.com',
            status=Order.Status.PAID,
            source=Order.Source.POPCUSTOMS,
            grand_total='24.00',
            shipping_method='Free shipping',
            shipping_address={
                'full_name': 'Ana Buyer', 'company_name': '', 'line1': '123 Market St', 'line2': 'Apt 4',
                'city': 'Reno', 'state': 'NV', 'postal_code': '89501', 'country': 'us', 'phone_number': '',
            },
        )
        self.product = Product.objects.create(name='Pop Mug', slug='pop-mug', default_source=Product.Source.POPCUSTOMS)
        self.variant = ProductVariant.objects.create(product=self.product, title='Default', sku='MUG-001', price='24.00', stock_quantity=3, is_default=True)
        self.item = OrderItem.objects.create(order=self.order, product=self.product, variant=self.variant, title='Pop Mug', sku='MUG-001', quantity=2, unit_price='12.00', source=Order.Source.POPCUSTOMS)

    def reply(self, body, status=200):
        response = Mock(status_code=status)
        response.json.return_value = body
        return response

    def run_job(self):
        queue_external_fulfillment_for_order(self.order)
        job = process_pending_fulfillment_jobs(provider=ChannelAccount.Provider.POPCUSTOMS)[0]
        self.order.refresh_from_db()
        return job

    def test_order_matches_the_documented_request(self, mock_post):
        mock_post.return_value = self.reply({'data': []})

        job = self.run_job()

        self.assertEqual(job.status, SyncJob.Status.SUCCEEDED, job.log)
        self.assertEqual(self.order.sync_state, Order.SyncState.SYNCED)
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], 'https://i.popcustoms.com/api/v1/stores/1/webhooks/orders?platform=General')
        self.assertEqual(json.loads(kwargs['data']), {
            'order_number': self.order.number,
            'line_items': [{'sku': 'MUG-001', 'quantity': 2}],
            'shipping_method': 'standard',
            'shipping_address': {
                'name': 'Ana Buyer', 'address': '123 Market St, Apt 4', 'city': 'Reno', 'state': 'NV',
                'zip_code': '89501', 'country_code': 'US', 'email': 'buyer@example.com',
            },
        })
        expected = base64.b64encode(hmac.new(b'test-pop-key', kwargs['data'], hashlib.sha256).digest()).decode()
        self.assertEqual(kwargs['headers']['x-hmac-sha256'], expected)
        self.assertEqual(kwargs['headers']['x-topic'], 'orders/paid')
        self.assertNotIn('test-pop-key', str(kwargs))

    def test_failures_are_not_taken_for_success(self, mock_post):
        replies = [
            self.reply({'message': 'Authentication failed', 'data': [], 'code': 401}),
            self.reply({'message': 'sku [MUG-001] not found.', 'data': [], 'code': 422}),
            self.reply({'message': 'Nope', 'data': []}, status=422),
            self.reply({'data': []}, status=302),
            self.reply({}),
            self.reply(['unexpected']),
        ]
        connector = PopCustomsConnector(self.channel)
        for reply in replies:
            mock_post.return_value = reply
            with self.subTest(reply=reply.json()), self.assertRaises(PopCustomsError):
                connector.submit_order(self.order, [{'sku': 'MUG-001', 'quantity': 1}])

    def test_refused_order_is_marked_failed_with_the_reason(self, mock_post):
        mock_post.return_value = self.reply({'message': 'sku [MUG-001] not found.', 'data': [], 'code': 422})

        job = self.run_job()

        self.assertEqual(job.status, SyncJob.Status.FAILED)
        self.assertIn('sku [MUG-001] not found.', job.log)
        self.assertEqual(self.order.sync_state, Order.SyncState.ERROR)

    def test_no_answer_warns_that_the_order_may_have_arrived(self, mock_post):
        mock_post.side_effect = requests.Timeout()

        job = self.run_job()
        process_pending_fulfillment_jobs()

        self.assertEqual(job.status, SyncJob.Status.FAILED)
        self.assertIn('check PopCustoms before sending it again', job.log)
        mock_post.assert_called_once()

    def test_incomplete_or_custom_orders_are_not_sent(self, mock_post):
        connector = PopCustomsConnector(self.channel)
        with self.assertRaisesMessage(ValueError, 'custom request'):
            connector.submit_order(self.order, [{'sku': 'MUG-001', 'quantity': 1, 'custom_request': 'Gift wrap'}])
        with self.assertRaisesMessage(ValueError, 'has no SKU'):
            connector.submit_order(self.order, [{'sku': '', 'quantity': 1}])
        self.order.shipping_address = {}
        with self.assertRaisesMessage(ValueError, 'no street address'):
            connector.submit_order(self.order, [{'sku': 'MUG-001', 'quantity': 1}])
        mock_post.assert_not_called()

    def test_order_cancelled_while_queued_is_not_sent(self, mock_post):
        queue_external_fulfillment_for_order(self.order)
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)

        job = process_pending_fulfillment_jobs()[0]

        self.assertEqual(job.status, SyncJob.Status.FAILED)
        mock_post.assert_not_called()

    def test_job_already_taken_by_another_run_is_not_sent_again(self, mock_post):
        job = queue_external_fulfillment_for_order(self.order)[0]
        SyncJob.objects.filter(pk=job.pk).update(status=SyncJob.Status.RUNNING)

        process_fulfillment_job(job)

        mock_post.assert_not_called()

    def test_connection_check(self, mock_post):
        mock_post.return_value = self.reply({'message': f'sku [{CHECK_SKU}] not found.', 'data': [], 'code': 422})
        out = StringIO()
        call_command('check_popcustoms', stdout=out)
        self.assertIn('as expected', out.getvalue())
        self.assertEqual(json.loads(mock_post.call_args.kwargs['data'])['line_items'], [{'sku': CHECK_SKU, 'quantity': 1}])

        for body in ({'message': 'Authentication failed', 'data': [], 'code': 401}, {'data': []}):
            mock_post.return_value = self.reply(body)
            with self.assertRaises(CommandError):
                call_command('check_popcustoms', stdout=out)


class EtsyConnectorTests(TestCase):
    @override_settings(ETSY_API_KEY='etsy-key', ETSY_SHARED_SECRET='etsy-secret')
    def test_etsy_headers_use_env_keystring_and_shared_secret(self):
        channel = ChannelAccount.objects.create(
            provider=ChannelAccount.Provider.ETSY,
            name='Etsy TG11',
            account_identifier='12345',
            access_token='token-value',
        )

        headers = EtsyConnector(channel)._headers()

        self.assertEqual(headers['x-api-key'], 'etsy-key:etsy-secret')
        self.assertEqual(headers['Authorization'], 'Bearer token-value')

    @override_settings(ETSY_API_KEY='etsy-key', ETSY_SHARED_SECRET='etsy-secret')
    def test_etsy_config_can_override_env_credentials(self):
        channel = ChannelAccount.objects.create(
            provider=ChannelAccount.Provider.ETSY,
            name='Etsy TG11',
            account_identifier='12345',
            access_token='token-value',
            config={'api_key': 'override-key', 'shared_secret': 'override-secret', 'shop_id': '67890'},
        )
        connector = EtsyConnector(channel)

        self.assertEqual(connector.shop_id, '67890')
        self.assertEqual(connector._headers()['x-api-key'], 'override-key:override-secret')

    @override_settings(
        POPCUSTOMS_API_KEY='test-pop-key',
        POPCUSTOMS_LISTINGS_ENDPOINT='https://i.popcustoms.test/stores/27713/listings',
        POPCUSTOMS_API_HEADER='X-API-Key',
    )
    @patch('connectors.popcustoms.requests.request')
    def test_popcustoms_upsert_listing_posts_catalog_payload(self, mock_request):
        product = Product.objects.create(name='Pop Tee', slug='pop-tee', default_source=Product.Source.POPCUSTOMS, description='Soft tee')
        variant = ProductVariant.objects.create(product=product, title='Default', sku='TEE-001', price='28.00', stock_quantity=7, is_default=True)
        channel = ChannelAccount.objects.create(provider=ChannelAccount.Provider.POPCUSTOMS, name='PopCustoms', account_identifier='TG11')
        listing = ExternalListing.objects.create(provider=ChannelAccount.Provider.POPCUSTOMS, channel_account=channel, product=product, variant=variant, external_listing_id='')
        mock_response = Mock()
        mock_response.content = b'{}'
        mock_response.json.return_value = {'id': 'pop-listing-1', 'product_id': 'pop-product-1', 'url': 'https://pop.example/listing'}
        mock_response.raise_for_status.return_value = None
        mock_request.return_value = mock_response

        result = PopCustomsConnector(channel).upsert_listing(listing)

        self.assertEqual(result['status'], 'synced')
        method, url = mock_request.call_args.args[:2]
        self.assertEqual(method, 'post')
        self.assertEqual(url, 'https://i.popcustoms.test/stores/27713/listings')
        self.assertEqual(mock_request.call_args.kwargs['json']['sku'], 'TEE-001')
        listing.refresh_from_db()
        self.assertEqual(listing.external_listing_id, 'pop-listing-1')
        self.assertEqual(listing.sync_state, ExternalListing.SyncState.SYNCED)

    @override_settings(
        POPCUSTOMS_API_KEY='test-pop-key',
        POPCUSTOMS_LISTINGS_ENDPOINT='https://i.popcustoms.test/stores/27713/listings',
    )
    @patch('connectors.popcustoms.requests.request')
    def test_popcustoms_imports_remote_listing_to_product(self, mock_request):
        channel = ChannelAccount.objects.create(provider=ChannelAccount.Provider.POPCUSTOMS, name='PopCustoms', account_identifier='TG11')
        mock_response = Mock()
        mock_response.content = b'{}'
        mock_response.json.return_value = {
            'listings': [
                {'id': 'remote-1', 'title': 'Remote Mug', 'description': 'Imported mug', 'sku': 'REMOTE-MUG', 'price': '19.50', 'quantity': 4, 'url': 'https://pop.example/remote-1'}
            ]
        }
        mock_response.raise_for_status.return_value = None
        mock_request.return_value = mock_response

        listings = import_channel_listings(channel)

        self.assertEqual(len(listings), 1)
        self.assertEqual(listings[0].product.name, 'Remote Mug')
        self.assertEqual(listings[0].variant.sku, 'REMOTE-MUG')
        self.assertEqual(listings[0].variant.stock_quantity, 4)

    @override_settings(ETSY_API_KEY='etsy-key', ETSY_SHARED_SECRET='etsy-secret')
    @patch('connectors.etsy.requests.request')
    def test_etsy_upsert_listing_creates_draft_and_pushes_inventory(self, mock_request):
        product = Product.objects.create(name='Etsy Candle', slug='etsy-candle', default_source=Product.Source.ETSY, description='Soy candle')
        variant = ProductVariant.objects.create(product=product, title='Default', sku='CANDLE-001', price='12.00', stock_quantity=5, is_default=True)
        channel = ChannelAccount.objects.create(
            provider=ChannelAccount.Provider.ETSY,
            name='Etsy TG11',
            account_identifier='12345',
            access_token='token-value',
            config={'taxonomy_id': '1', 'shipping_profile_id': '2', 'readiness_state_id': '3'},
        )
        listing = ExternalListing.objects.create(provider=ChannelAccount.Provider.ETSY, channel_account=channel, product=product, variant=variant, external_listing_id='')
        create_response = Mock()
        create_response.content = b'{}'
        create_response.json.return_value = {'listing_id': 98765, 'url': 'https://etsy.example/listing/98765'}
        create_response.raise_for_status.return_value = None
        inventory_response = Mock()
        inventory_response.content = b'{}'
        inventory_response.json.return_value = {'ok': True}
        inventory_response.raise_for_status.return_value = None
        mock_request.side_effect = [create_response, inventory_response]

        result = EtsyConnector(channel).upsert_listing(listing)

        self.assertEqual(result['status'], 'synced')
        self.assertEqual(mock_request.call_args_list[0].args[0], 'post')
        self.assertIn('/shops/12345/listings', mock_request.call_args_list[0].args[1])
        self.assertEqual(mock_request.call_args_list[0].kwargs['data']['sku'], 'CANDLE-001')
        self.assertEqual(mock_request.call_args_list[1].args[0], 'put')
        self.assertIn('/listings/98765/inventory', mock_request.call_args_list[1].args[1])
        listing.refresh_from_db()
        self.assertEqual(listing.external_listing_id, '98765')

    @override_settings(ETSY_API_KEY='etsy-key', ETSY_SHARED_SECRET='etsy-secret')
    @patch('connectors.etsy.requests.request')
    def test_etsy_imports_shop_listing_to_product(self, mock_request):
        channel = ChannelAccount.objects.create(
            provider=ChannelAccount.Provider.ETSY,
            name='Etsy TG11',
            account_identifier='12345',
            access_token='token-value',
        )
        mock_response = Mock()
        mock_response.content = b'{}'
        mock_response.json.return_value = {
            'results': [
                {'listing_id': 456, 'title': 'Etsy Dice', 'description': 'Sharp resin dice', 'sku': 'DICE-001', 'price': {'amount': '35.00'}, 'quantity': 2, 'url': 'https://etsy.example/listing/456'}
            ]
        }
        mock_response.raise_for_status.return_value = None
        mock_request.return_value = mock_response

        listings = import_channel_listings(channel)

        self.assertEqual(len(listings), 1)
        self.assertEqual(listings[0].external_listing_id, '456')
        self.assertEqual(listings[0].product.default_source, Product.Source.ETSY)
        self.assertEqual(listings[0].variant.price, listings[0].variant.price.__class__('35.00'))
