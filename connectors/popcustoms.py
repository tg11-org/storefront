from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import requests
from django.conf import settings
from django.utils import timezone

from .base import BaseConnector

CHECK_SKU = 'TG11-CHECK-NOT-A-REAL-SKU'


class PopCustomsError(Exception):
    """PopCustoms refused an order, or did not clearly accept it."""


class PopCustomsConnector(BaseConnector):
    provider = 'popcustoms'

    def _config_value(self, key: str, setting_name: str, default: str = '') -> str:
        return self.channel_account.config.get(key) or getattr(settings, setting_name, default)

    @property
    def orders_endpoint(self) -> str:
        endpoint = self._config_value('orders_endpoint', 'POPCUSTOMS_ORDERS_ENDPOINT')
        # Our example settings used to leave out /api/v1.
        return endpoint.replace('://i.popcustoms.com/stores/', '://i.popcustoms.com/api/v1/stores/')

    @property
    def listings_endpoint(self) -> str:
        return self._config_value('listings_endpoint', 'POPCUSTOMS_LISTINGS_ENDPOINT')

    @property
    def inventory_endpoint(self) -> str:
        return self._config_value('inventory_endpoint', 'POPCUSTOMS_INVENTORY_ENDPOINT')

    @property
    def api_key(self) -> str:
        return self._config_value('api_key', 'POPCUSTOMS_API_KEY')

    @property
    def api_header(self) -> str:
        return self._config_value('api_header', 'POPCUSTOMS_API_HEADER', 'X-API-Key')

    @property
    def api_value_prefix(self) -> str:
        return self._config_value('api_value_prefix', 'POPCUSTOMS_API_VALUE_PREFIX')

    def _headers(self) -> dict[str, str]:
        headers = {'Content-Type': 'application/json'}
        if self.api_key:
            headers[self.api_header] = f'{self.api_value_prefix}{self.api_key}'
        return headers

    def _listing_url(self, listing_id: str = '') -> str:
        endpoint = self.listings_endpoint.rstrip('/')
        if not endpoint:
            return ''
        detail_template = self.channel_account.config.get('listing_detail_endpoint_template', '')
        if listing_id and detail_template:
            return detail_template.format(listing_id=listing_id, product_id=listing_id)
        if listing_id:
            return f'{endpoint}/{listing_id}'
        return endpoint

    def _inventory_url(self, listing_id: str = '') -> str:
        endpoint = (self.inventory_endpoint or self.listings_endpoint).rstrip('/')
        if not endpoint:
            return ''
        inventory_template = self.channel_account.config.get('inventory_endpoint_template', '')
        if inventory_template:
            return inventory_template.format(listing_id=listing_id, product_id=listing_id)
        if listing_id:
            return f'{endpoint}/{listing_id}/inventory'
        return endpoint

    def _request_json(self, method: str, url: str, **kwargs) -> dict | list:
        response = requests.request(method, url, headers=self._headers(), timeout=30, **kwargs)
        response.raise_for_status()
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {'raw': response.text}

    def _listing_payload(self, listing) -> dict:
        product = listing.product
        variant = listing.variant or product.primary_variant
        if not variant:
            raise ValueError(f'{product.name} does not have a variant to sync.')
        return {
            'listing_id': listing.external_listing_id,
            'external_product_id': listing.external_product_id,
            'external_variant_id': listing.external_variant_id,
            'title': product.name,
            'description': product.description or product.short_description,
            'short_description': product.short_description,
            'product_type': product.product_type,
            'source': product.default_source,
            'is_active': product.is_active and variant.is_active,
            'sku': variant.sku,
            'variant_title': variant.title,
            'price': str(variant.price),
            'compare_at_price': str(variant.compare_at_price) if variant.compare_at_price is not None else '',
            'quantity': variant.stock_quantity,
            'weight_oz': str(variant.weight_oz),
            'dimensions_in': {
                'length': str(variant.length_in),
                'width': str(variant.width_in),
                'height': str(variant.height_in),
            },
            'origin_country': variant.origin_country,
            'hs_code': variant.hs_code,
            'supplier': {
                'price': str(variant.supplier_price) if variant.supplier_price is not None else '',
                'compare_at': str(variant.supplier_compare_at) if variant.supplier_compare_at is not None else '',
                'sale_price': str(variant.supplier_sale_price) if variant.supplier_sale_price is not None else '',
                'sale_start': variant.supplier_sale_start.isoformat() if variant.supplier_sale_start else '',
                'sale_end': variant.supplier_sale_end.isoformat() if variant.supplier_sale_end else '',
            },
            'metadata': {
                'local_product_id': product.pk,
                'local_variant_id': variant.pk,
                'channel_account': self.channel_account.account_identifier,
            },
        }

    def _coerce_listings(self, payload: dict | list) -> list[dict]:
        if isinstance(payload, list):
            return payload
        for key in ('listings', 'products', 'items', 'data', 'results'):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        return []

    def validate_configuration(self) -> None:
        missing = []
        if not self.api_key:
            missing.append('api_key')
        if missing:
            raise ValueError(f'PopCustoms connector missing configuration: {", ".join(missing)}')

    def validate_order_configuration(self) -> None:
        self.validate_configuration()
        if not self.orders_endpoint:
            raise ValueError('PopCustoms connector missing configuration: orders_endpoint')

    def validate_listing_configuration(self) -> None:
        self.validate_configuration()
        if not self.listings_endpoint:
            raise ValueError('PopCustoms connector missing configuration: listings_endpoint')

    def pull_orders(self) -> list[dict]:
        orders_endpoint = self.channel_account.config.get('pull_orders_endpoint', '')
        if not orders_endpoint:
            return []
        self.validate_configuration()
        payload = self._request_json('get', orders_endpoint)
        if isinstance(payload, list):
            return payload
        for key in ('orders', 'data', 'results', 'items'):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        return []

    def pull_listings(self) -> list[dict]:
        self.validate_listing_configuration()
        return self._coerce_listings(self._request_json('get', self.listings_endpoint))

    def upsert_listing(self, listing) -> dict:
        self.validate_listing_configuration()
        payload = self._listing_payload(listing)
        listing_id = listing.external_listing_id
        method = 'put' if listing_id else 'post'
        result = self._request_json(method, self._listing_url(listing_id), json=payload)
        response_listing = result.get('listing', result) if isinstance(result, dict) else {}
        external_id = str(
            response_listing.get('id')
            or response_listing.get('listing_id')
            or response_listing.get('product_id')
            or listing.external_listing_id
        )
        if external_id:
            listing.external_listing_id = external_id
        listing.external_product_id = str(response_listing.get('product_id') or listing.external_product_id or external_id)
        listing.external_variant_id = str(response_listing.get('variant_id') or response_listing.get('sku') or listing.external_variant_id)
        listing.listing_url = response_listing.get('url') or response_listing.get('listing_url') or listing.listing_url
        listing.metadata = {**listing.metadata, 'last_push_payload': payload, 'last_push_response': result}
        listing.sync_state = listing.SyncState.SYNCED
        listing.last_synced_at = timezone.now()
        listing.save(update_fields=[
            'external_listing_id',
            'external_product_id',
            'external_variant_id',
            'listing_url',
            'metadata',
            'sync_state',
            'last_synced_at',
        ])
        return {'status': 'synced', 'provider': self.provider, 'listing_id': listing.external_listing_id, 'response': result}

    def push_inventory(self, listing, quantity: int) -> dict:
        self.validate_listing_configuration()
        if not listing.external_listing_id:
            raise ValueError('Cannot push PopCustoms inventory before the listing has an external_listing_id.')
        payload = {
            'listing_id': listing.external_listing_id,
            'product_id': listing.external_product_id,
            'variant_id': listing.external_variant_id,
            'sku': getattr(listing.variant, 'sku', ''),
            'quantity': int(quantity),
        }
        result = self._request_json('put', self._inventory_url(listing.external_listing_id), json=payload)
        listing.metadata = {**listing.metadata, 'last_inventory_payload': payload, 'last_inventory_response': result}
        listing.sync_state = listing.SyncState.SYNCED
        listing.last_synced_at = timezone.now()
        listing.save(update_fields=['metadata', 'sync_state', 'last_synced_at'])
        if listing.variant:
            listing.variant.stock_quantity = max(0, int(quantity))
            listing.variant.last_sync_at = timezone.now()
            listing.variant.save(update_fields=['stock_quantity', 'last_sync_at'])
        return {'status': 'inventory_synced', 'provider': self.provider, 'listing_id': listing.external_listing_id, 'response': result}

    def _order_headers(self, body: bytes) -> dict[str, str]:
        digest = hmac.new(self.api_key.strip().encode('utf-8'), body.strip(), hashlib.sha256).digest()
        return {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'x-topic': 'orders/paid',
            'x-hmac-sha256': base64.b64encode(digest).decode('ascii'),
        }

    def _order_payload(self, order, items: list[dict]) -> dict:
        address = order.shipping_address or {}
        country = str(address.get('country') or '').strip().upper()
        street = ', '.join(
            part for part in (str(address.get(key) or '').strip() for key in ('line1', 'line2', 'company_name')) if part
        )
        problems = []
        if not items:
            problems.append('no items')
        if not address.get('full_name'):
            problems.append('no recipient name')
        if not address.get('line1'):
            problems.append('no street address')
        if len(country) != 2:
            problems.append('no two-letter country code')
        for item in items:
            title = item.get('title') or 'item'
            if not item.get('sku'):
                problems.append(f'{title} has no SKU')
            if str(item.get('custom_request') or '').strip():
                problems.append(f'{title} has a custom request, which PopCustoms orders cannot carry')
        if problems:
            raise ValueError(f'Not sent to PopCustoms: {"; ".join(problems)}.')

        shipping_address = {
            'name': address['full_name'],
            'address': street,
            'city': address.get('city', ''),
            'state': address.get('state', ''),
            'zip_code': address.get('postal_code', ''),
            'country_code': country,
            'phone_number': address.get('phone_number', ''),
            'email': order.email,
        }
        return {
            'order_number': order.number,
            'line_items': [{'sku': item['sku'], 'quantity': int(item.get('quantity', 1))} for item in items],
            'shipping_method': 'express' if (order.shipping_method or '').strip().lower() == 'express' else 'standard',
            'shipping_address': {key: value for key, value in shipping_address.items() if value},
        }

    def _post_order(self, payload: dict) -> tuple[int, str, dict]:
        """Send one signed order. Returns the real status code, the message and the reply.

        PopCustoms reports some failures inside an HTTP 200 reply, so the code in the body wins.
        """
        # Sign the exact bytes that are sent.
        body = json.dumps(payload).encode('utf-8')
        try:
            # A redirect would turn this into a GET that looks like a success.
            response = requests.post(
                self.orders_endpoint, data=body, headers=self._order_headers(body), timeout=30, allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise PopCustomsError(
                f'No answer from PopCustoms ({type(exc).__name__}). The order may still have arrived: '
                'check PopCustoms before sending it again.'
            ) from exc
        try:
            reply = response.json()
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            return response.status_code, 'The reply was not in the documented format.', {}
        code = response.status_code
        if 200 <= code < 300 and reply.get('code') not in (None, ''):
            try:
                code = int(reply['code'])
            except (TypeError, ValueError):
                code = 0
        return code, str(reply.get('message') or ''), reply

    def submit_order(self, order, items: list[dict]) -> dict:
        self.validate_order_configuration()
        code, message, reply = self._post_order(self._order_payload(order, items))
        # Success is documented as {"data": []}, with no order id.
        if not 200 <= code < 300 or 'data' not in reply:
            raise PopCustomsError(f'PopCustoms did not confirm the order ({code}): {message or "no reason given"}')
        return {'status': 'submitted', 'provider': self.provider, 'response': reply}

    def check_connection(self) -> tuple[bool, str]:
        """Send an order for a SKU that does not exist, which PopCustoms should refuse."""
        self.validate_order_configuration()
        code, message, _ = self._post_order({
            'order_number': f'CONNECTION-CHECK-{int(time.time())}',
            'line_items': [{'sku': CHECK_SKU, 'quantity': 1}],
            'shipping_address': {'name': 'Connection check', 'address': 'Do not ship', 'country_code': 'US'},
        })
        if code == 422 and CHECK_SKU in message and 'not found' in message.lower():
            return True, 'PopCustoms accepted the signature and refused the made-up SKU, as expected.'
        if code == 401:
            return False, f'PopCustoms refused the sign-in ({message}). The API key is wrong, or a login token is needed too.'
        if 200 <= code < 300:
            return False, 'PopCustoms accepted the check as an order. Look for CONNECTION-CHECK in PopCustoms and cancel it.'
        return False, f'Unexpected answer ({code}): {message}'
