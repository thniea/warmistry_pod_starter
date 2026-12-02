"""Merchize external catalog orders. An import receipt and a production order have different IDs."""
from collections import Counter
import re

from .config import settings
from .db import SessionLocal
from .ingestion import obj, safe_http_url, shipping_phone
from .models import DirectSku
from .providers import AmbiguousSend, Provider, ProviderError, ProviderResponseError, validated_artworks

IDENTIFIER = 'warmistry'
ARTWORK_FIELDS = {'front', 'back', 'sleeve', 'hood'}


class Merchize(Provider):
    name = 'merchize'

    def endpoint(self, path):
        base = settings.merchize_base.rstrip('/')
        if not re.fullmatch(r'https://[a-z0-9-]+\.merchize\.com/[A-Za-z0-9_-]+/bo-api', base):
            raise ProviderError('Check the store-specific Merchize API base URL.')
        return base + path

    def headers(self):
        if not settings.merchize_token:
            raise ProviderError('Merchize access token is missing.')
        return {'Authorization': 'Bearer ' + settings.merchize_token, 'Content-Type': 'application/json'}

    def read(self, method, path, **kwargs):
        response = self._request(method, self.endpoint(path), headers=self.headers(), **kwargs)
        if response.get('success') is not True or 'data' not in response:
            raise ProviderError('Merchize did not confirm the lookup.')
        return response['data']

    def catalog(self, code):
        if not re.fullmatch(r'[A-Za-z0-9_-]{3,80}', code):
            raise ProviderError('Enter a valid Merchize product code.')
        data = self.read('GET', '/product/catalog', params={'search': code, 'limit': 50, 'page': 1})
        rows = data.get('products') if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ProviderError('Merchize did not return a product catalog.')
        matches = [r for r in rows if r.get('sku') == code]
        if len(matches) != 1:
            raise ProviderError('The exact product code was not found in the Merchize catalog.')
        return matches[0]

    def search_orders(self, refs):
        rows = []
        for ref in dict.fromkeys(refs):
            # Merchize reports absence for the request as a whole. Look up each alias alone.
            try:
                data = self.read('POST', '/order/external/orders/list-orders-detail',
                                 json={'orders': [{'external_number': ref}]})
            except ProviderResponseError as exc:
                if exc.response == {'success': False, 'message': 'Order does not exist'}:
                    continue
                raise
            if not isinstance(data, list):
                raise ProviderError('Merchize did not confirm the external order search.')
            rows.extend(data)
        return rows

    def check_unused(self, ref):
        if self.search_orders([ref, ref.lstrip('#')]):
            raise ProviderError('Merchize found an existing or ambiguous order for this reference.')

    def prepare_create(self, external_ref, order, items):
        sh = obj(order.shipping_json, {})
        address = {'full_name': sh.get('name') or ' '.join(filter(None, (sh.get('firstName'), sh.get('lastName')))) or order.customer_name,
                   'address_1': sh.get('address1'), 'address_2': sh.get('address2') or '',
                   'city': sh.get('city'), 'state': sh.get('provinceCode') or sh.get('province') or '',
                   'postcode': sh.get('zip'), 'country': sh.get('countryCodeV2') or sh.get('country_code') or sh.get('country'),
                   'email': order.customer_email, 'phone': shipping_phone(sh)}
        if not address['full_name'] or not re.fullmatch('[A-Za-z]{2}', address['country'] or ''):
            raise ProviderError('Merchize requires the shipping recipient and a two-letter country code.')
        rows = []
        with SessionLocal() as db:
            for item in items:
                mapping = db.get(DirectSku, item.sku)
                if (not mapping or not mapping.confirmed or mapping.provider != self.name or
                        mapping.provider_variant_id != item.variant_id or not mapping.fulfilled_sku):
                    raise ProviderError('The approved Merchize variant is missing or has changed.')
                art = validated_artworks(item)
                if set(art) != set(obj(mapping.printarea_keys_json, [])) or not set(art) <= ARTWORK_FIELDS:
                    raise ProviderError('The print files differ from the approved Merchize artwork positions.')
                preview = safe_http_url(item.preview_url)
                if not preview:
                    raise ProviderError('Merchize requires a product preview image.')
                rows.append({'sku': item.sku, 'merchize_sku': mapping.fulfilled_sku,
                             'quantity': item.remaining, 'image': preview,
                             **{'design_' + key: url for key, url in art.items()}})
        return (self.endpoint('/order/external/orders/catalog'), self.headers(),
                {'order_id': external_ref, 'identifier': IDENTIFIER, 'shipping_info': address, 'items': rows})

    def send_create(self, url, headers, body):
        result = self._request('POST', url, headers=headers, json=body)
        receipt = result.get('data') or {}
        source = receipt.get('data') or {}
        if (result.get('success') is not True or not receipt.get('_id') or receipt.get('is_deleted') or
                source.get('order_id') != body['order_id'] or source.get('identifier') != IDENTIFIER):
            raise AmbiguousSend('Merchize did not confirm the import receipt for this order.')
        return 'import:' + str(receipt['_id'])

    def matched_order(self, job):
        ref = job.supplier_reference
        rows = self.search_orders([ref])
        if not rows:
            return None
        if len(rows) != 1:
            raise ProviderError('Multiple Merchize orders share this external number.')
        row = rows[0]
        code = row.get('code')
        if not code or row.get('external_number') != ref or row.get('identifier') != IDENTIFIER:
            raise ProviderError('Merchize order identity does not match the approved submission.')
        if job.status == 'uncertain' or not job.remote_id.startswith('import:'):
            if job.remote_id != code:
                raise ProviderError('Enter the verified Merchize order code for reconciliation.')
        return row

    def get(self, job):
        row = self.matched_order(job)
        base = {'remote_id': job.remote_id, 'external_ref': job.supplier_reference, 'shipments': [], 'status': 'submitted'}
        if row is None:
            if job.status == 'uncertain':
                raise ProviderError('Merchize has not returned a matching order.')
            return base
        from .fulfillment_times import acceptance, service_evidence
        base.update(acceptance(row))
        base.update(service_evidence(row))
        code = row['code']
        if str(row.get('order_status', '')).lower() in ('canceled', 'cancelled'):
            return {**base, 'status': 'cancelled'}
        path = '/order/external/orders/'
        scans = self.read('GET', path + 'order-progress', params={'code': code})
        if not isinstance(scans, list):
            raise ProviderError('Invalid Merchize progress response.')
        progress = [r for r in scans if r.get('code') == code and r.get('external_number') == job.supplier_reference
                    and r.get('identifier') == IDENTIFIER]
        if len(progress) != 1 and scans:
            raise ProviderError('Merchize progress does not identify the requested order.')
        events = {e.get('event') for r in progress for e in r.get('order_progress', []) if e.get('status') == 'done'}
        base['status'] = next((state for event, state in (
            ('delivered','delivered'), ('in_transit','shipped'), ('shipment_started','shipped'),
            ('in_production','production'), ('fulfillment_cost_paid','accepted')) if event in events), 'submitted')
        parcels = self.read('GET', path + 'tracking', params={'code': code})
        if not isinstance(parcels, list):
            raise ProviderError('Invalid Merchize tracking response.')
        base['shipments'] = [p for p in parcels if p.get('has_tracking') and
                             (p.get('order_code') == code or str(p.get('name','')).startswith(code + '-'))]
        return base


def release_import(job_id, actor_id, supplier=None):
    """Push only an individually approved manual order, at most once. Polling stays read-only."""
    from sqlalchemy import select
    from .dispatch_policy import policy
    from .models import Activity, Event, Job, Order, User
    from .rbac import allowed, lock_access_changes

    supplier = supplier or Merchize()
    key = f'merchize:push:{job_id}'
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if not job or job.provider != 'merchize' or job.status != 'submitted':
            raise ProviderError('This Merchize job is not awaiting production release.')
        if db.scalar(select(Event.id).where(Event.key == key)):
            return 'Release already requested. Check the Merchize order before taking further action.'
        source = obj(job.submitted_snapshot, {})
        ref = job.supplier_reference
        supplied = supplier.matched_order(job)
        if not supplied:
            return 'Imported. Merchize is processing the receipt. Check again to release a manual order.'
        code = supplied['code']
        detail = supplier.read('GET', '/order/external/orders/order-detail', params={'code': code})
        if not isinstance(detail, dict) or (detail.get('code'), detail.get('external_number'), detail.get('identifier')) != (code, ref, IDENTIFIER):
            raise ProviderError('Merchize could not verify the imported order.')
        if detail.get('fulfill_manually') is False:
            return 'Merchize manages production release for this order.'
        if detail.get('fulfill_manually') is not True or detail.get('order_status') != 'unfulfilled':
            raise ProviderError('Check the production release status in Merchize.')
        expected = Counter()
        remote = Counter()
        for i in source.get('items', []):
            expected[i['sku']] += i['quantity']
        for i in detail.get('items') or []:
            remote[i.get('sku_seller') or i.get('sku')] += i['quantity']
        if not expected or expected != remote:
            raise ProviderError('Reconcile the imported Merchize items and quantities before production release.')
    with SessionLocal.begin() as db:
        lock_access_changes(db)
        rules = policy(db, lock=True)
        actor = db.get(User, actor_id, with_for_update=True)
        job = db.get(Job, job_id, with_for_update=True)
        if not actor or not actor.active or not allowed(db, actor, 'dispatch_live') or not rules.live_enabled:
            raise ProviderError('Live production release is unavailable for this account or mode.')
        order = db.get(Order, job.order_id, with_for_update=True)
        if (job.provider != 'merchize' or job.status != 'submitted' or job.needs_attention or order.cancelled or
                order.payment != 'PAID' or order.fulfillment not in ('', 'UNFULFILLED') or
                job.supplier_reference != ref or obj(job.submitted_snapshot, {}) != source or source.get('test_order') is not False):
            raise ProviderError('The order changed or needs reconciliation before production release.')
        if db.scalar(select(Event.id).where(Event.key == key)):
            return 'Release already requested. Check the Merchize order.'
        db.add(Event(key=key, source='merchize_push'))
        db.add(Activity(order_id=order.id, actor=str(actor.id), event='merchize_push_requested', detail=code))
    try:
        response = supplier._request('POST', supplier.endpoint('/order/external/orders/push'),
                                     headers=supplier.headers(), json={'order': {'code': code}})
        if response.get('success') is not True:
            raise ProviderError('Merchize did not confirm the production release.')
    except Exception:
        with SessionLocal.begin() as db:
            job = db.get(Job, job_id, with_for_update=True)
            job.needs_attention = True
            job.last_error = 'Merchize production release is unconfirmed. Check the existing order ' + code + '.'
        raise ProviderError('Reconcile the production release in Merchize before retrying.') from None
    with SessionLocal.begin() as db:
        job = db.get(Job, job_id, with_for_update=True)
        db.add(Activity(order_id=job.order_id, actor=str(actor_id), event='merchize_push_confirmed', detail=code))
        if job.status == 'submitted':
            job.status = job.raw_status = 'accepted'
    return 'Merchize confirmed the production release.'
