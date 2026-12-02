"""Read-only Teeinblue Seller API enrichment of orders already imported from Airtable.

This deliberately does not send orders or use Teeinblue's print-partner API.
The order detail URL template MUST be confirmed for the merchant's Seller API
before enabling. No speculative API endpoints or response parsing.
"""
from __future__ import annotations
import json
import logging
import os
import re
from collections import Counter
from time import monotonic, sleep
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit
import httpx
from sqlalchemy import String, cast, select
from .teeinblue_personalization import face_uuid, sources
from .config import settings
from .db import SessionLocal
from .ingestion import j, obj, safe_http_url, customization_uuid, customer_fields, recipient_name
from .models import Order, Item, Job, State, Activity, TeeinblueFulfillment
from .staff_metrics import record_rework
from .operations_queue import review_lines

logger = logging.getLogger(__name__)
from .source_routing import PROVIDERS
FINAL_OR_SENT = {'creating','sending','uncertain','submitted','accepted','production','partial','shipped','delivered','attention','cancelled'}
KEYS = ('items', 'order_items', 'line_items')

class TeeinblueSellerError(Exception):
    pass

def _order_number(order: Order) -> str:
    source = str(order.shopify_id or '')
    match = re.fullmatch(r'gid://shopify/Order/(\d+)', source)
    if match:
        return match.group(1)
    # No guessed match on ambiguous Airtable record names.
    return ''

def _url(order_id: str) -> str:
    template = settings.teeinblue_order_url_template.strip()
    if not template:
        raise TeeinblueSellerError('seller_endpoint_not_configured')
    if template.count('{order_id}') != 1:
        raise TeeinblueSellerError('seller_endpoint_requires_order_id_placeholder')
    if re.search(r'\{[^}]+\}', template.replace('{order_id}', '')):
        raise TeeinblueSellerError('seller_endpoint_has_unknown_placeholders')
    value = template.replace('{order_id}', quote(order_id, safe=''))
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or parsed.netloc.lower() != 'api.teeinblue.com'
            or parsed.username or parsed.password or parsed.port or parsed.fragment
            or not parsed.path.startswith('/')):
        raise TeeinblueSellerError('seller_endpoint_must_be_teeinblue_https')
    return value

def _document(value):
    if not isinstance(value, dict):
        raise TeeinblueSellerError('unexpected_order_response')
    data = value.get('data', value)
    if isinstance(data, dict) and isinstance(data.get('order'), dict):
        data = data['order']
    if not isinstance(data, dict):
        raise TeeinblueSellerError('unexpected_order_response')
    return data

def _shopify_id(value) -> str:
    raw = str(value or '').strip()
    match = re.fullmatch(r'(?:gid://shopify/Order/)?(\d+)', raw)
    return match.group(1) if match else ''

def _verified_document(document: dict, order: Order) -> bool:
    # Teeinblue's internal order ID is not necessarily the Shopify order ID.
    # Require a Shopify/platform reference in the response.
    candidate = document.get('shopify_order_id') or document.get('shopifyOrderId')
    candidate = candidate or document.get('platform_order_id') or document.get('platformOrderId')
    candidate = candidate or document.get('reference_order_id')
    if not candidate or _shopify_id(candidate) != _order_number(order):
        return False
    # When the API returns shop identity, require the same connected store.
    remote_shop = (document.get('platform_domain') or document.get('shop_domain')
                   or document.get('shop') or '')
    if isinstance(remote_shop, dict):
        remote_shop = remote_shop.get('domain') or remote_shop.get('shop_domain') or ''
    if remote_shop and settings.shop_domain and str(remote_shop).lower() != settings.shop_domain.lower():
        return False
    return True

def _get(document: dict, *keys):
    for key in keys:
        value = document.get(key)
        if value is not None and value != '':
            return value
    return None

def _shipping(document: dict) -> dict:
    raw = _get(document, 'address', 'shipping_address', 'shippingAddress', 'recipient')
    if not isinstance(raw, dict):
        return {}
    result = {}
    aliases = {
        'name':('name','full_name','recipient_name'),
        'firstName':('first_name','firstName'),
        'lastName':('last_name','lastName'),
        'address1':('address1','address_1','address_line_1','street1'),
        'address2':('address2','address_2','address_line_2','street2'),
        'city':('city',),
        'provinceCode':('province_code','provinceCode','state_code','stateCode'),
        'province':('province','state','region'),
        'zip':('zip','postal_code','postcode','zipcode'),
        'countryCodeV2':('country_code','countryCode','country_code_v2','countryCodeV2'),
        'phone':('phone','phone_number','phoneNumber','shipping_phone')
    }
    for key,variants in aliases.items():
        value = _get(raw,*variants)
        if isinstance(value,(str,int,float)) and str(value).strip():
            result[key] = str(value).strip()[:255]
    if result.get('countryCodeV2'):
        code = result['countryCodeV2'].upper()
        if re.fullmatch(r'[A-Z]{2}',code):
            result['countryCodeV2'] = code
        else:
            del result['countryCodeV2']
    return result

def _lines(document: dict):
    for key in KEYS:
        value = document.get(key)
        if isinstance(value,list):
            return [x for x in value if isinstance(x,dict)]
    return []

def _customization_ids(properties):
    result = set()
    if isinstance(properties, dict):
        properties = [{'key':k,'value':v} for k,v in properties.items()]
    for prop in properties if isinstance(properties, list) else ():
        if not isinstance(prop, dict):
            continue
        key = prop.get('key') or prop.get('name')
        if key in ('_customization_id','customization_id','Customization ID'):
            uid = customization_uuid(prop.get('value'))
        elif key == 'Airtable Image Preview':
            uid = customization_uuid(prop.get('customization_uuid'))
        else:
            continue
        if uid:
            result.add(uid)
    return result


def _line_matches(order: Order, remote: dict):
    # Use a verifiable line ID or unique exact SKU + variant. Never use array index.
    raw_id = _get(remote,'shopify_line_item_id','shopifyLineItemId','platform_line_item_id')
    if raw_id:
        raw_id=str(raw_id)
        matches=[x for x in order.items if str(x.shopify_id)==raw_id or
                 str(x.shopify_id).endswith('/'+raw_id)]
        if len(matches)==1:
            return matches[0]
        return None
    platform_sku=_get(remote,'platform_sku')
    sku=platform_sku or _get(remote,'sku','variant_sku','variantSku')
    if isinstance(remote.get('variant'),dict) and not sku:
        sku=remote['variant'].get('sku')
    if not isinstance(sku,str) or not sku.strip():
        return None
    choices=[x for x in order.items if x.sku and x.sku.strip()==sku.strip()]
    variant=_get(remote,'variant_title','variantTitle','variant_name')
    if not platform_sku and isinstance(variant,str) and variant.strip():
        choices=[x for x in choices if x.variant.strip()==variant.strip()]
    if len(choices)>1:
        remote_ids = _customization_ids(remote.get('properties'))
        for area in remote.get('print_areas') or ():
            if isinstance(area, dict) and (uid := customization_uuid(area.get('customization_uuid'))):
                remote_ids.add(uid)
        if uid := customization_uuid(remote.get('customization_id')):
            remote_ids.add(uid)
        if len(remote_ids)!=1:
            return None
        choices = [item for item in choices if _customization_ids(obj(item.properties_json, [])) == remote_ids]
    return choices[0] if len(choices)==1 else None


def _matched_lines(order, document):
    lines = [(remote, _line_matches(order, remote)) for remote in _lines(document)]
    counts = Counter(item.id for _, item in lines if item is not None)
    return [(remote, item if item is not None and counts[item.id] == 1 else None)
            for remote, item in lines]

FULFILLMENT_RANK = {
    'unknown': 0,
    'pending': 1, 'generating': 1, 'partially_generating': 1, 'paused': 1,
    'partially_paused': 1, 'error': 1, 'partially_error': 1, 'missing': 1, 'customized': 1,
    'ready': 2, 'partially_ready': 2,
    'sending': 3, 'partially_sending': 3,
    'sent': 4, 'partially_sent': 4, 'partial': 5, 'fulfilled': 6,
    'cancelled': 7, 'not_eligible': 7, 'restocked': 7,
}
ORDER_TIB_STATUS = dict(enumerate((
    'pending', 'generating', 'partially_generating', 'paused', 'partially_paused',
    'ready', 'partially_ready', 'sending', 'partially_sending', 'sent', 'partially_sent',
    'fulfilled', 'partial', 'error', 'partially_error', 'cancelled', 'missing',
), 1))
LINE_TIB_STATUS = {
    1: 'generating', 2: 'ready', 3: 'paused', 6: 'sending', 7: 'error',
    8: 'sent', 9: 'fulfilled', 10: 'cancelled', 11: 'pending', 12: 'customized', 13: 'missing',
}


def _fulfillment_status(value, numeric_codes=None):
    key = re.sub(r'[\s_-]+', ' ', str(value or '').strip().casefold())
    if numeric_codes and key.isascii() and key.isdigit() and len(key) <= 2:
        return numeric_codes.get(int(key), 'unknown')
    return {
        'draft': 'pending', 'pending': 'pending', 'unfulfilled': 'pending',
        'ready': 'ready', 'ready to fulfill': 'ready',
        'sending': 'sending', 'partially sending': 'partially_sending',
        'sent': 'sent', 'partially sent': 'partially_sent',
        'partially fulfilled': 'partial', 'partial': 'partial',
        'fulfilled': 'fulfilled', 'cancelled': 'cancelled', 'canceled': 'cancelled',
        'not eligible': 'not_eligible', 'restocked': 'restocked',
    }.get(key, 'unknown')


def _face_sources(remote, previous):
    """Read the Seller API's optional include_customization expansion, by named face."""
    from .providers import artwork_area
    result = dict(previous)
    areas = remote.get('print_areas')
    if not isinstance(areas, list):
        return result
    mapped = [artwork_area(a.get('key')) if isinstance(a,dict) else None for a in areas]
    counts = Counter(mapped)
    for area, raw in zip(mapped, areas):
        if not area:
            continue
        if counts[area] != 1:
            result.pop(area, None)
            continue
        revision = str(raw.get('updated_at') or '')
        stamp = str(raw.get('customization_id') or '')
        old = result.get(area, {})
        if (revision and old.get('revision') != revision) or (stamp and old.get('customization_id') != stamp):
            old = {}
        face = {**old, 'revision': revision or old.get('revision',''),
                'customization_id': stamp or old.get('customization_id','')}
        fresh = sources(raw)
        if isinstance(raw.get('customization'), dict) and ('data' in raw['customization'] or '1306775' in raw['customization']):
            for key in ('photo_template','versions','templates','upload_layers','layer_values','layer_photos'):
                face.pop(key, None)
        if isinstance(raw.get('artworks'), list):
            face.pop('artwork_ids', None)
        face.update(fresh)
        if any(face.values()):
            result[area] = face
        else:
            result.pop(area, None)
    return {key:value for key,value in result.items() if key in mapped}


def _read_face_details(document, order, headers, get):
    from .providers import artwork_area
    if not _verified_document(document, order):
        return
    cache = {}
    for remote, item in _matched_lines(order, document):
        if item is None:
            continue
        areas = [a for a in remote.get('print_areas') or [] if isinstance(a, dict)]
        local_ids = _customization_ids(obj(item.properties_json, []))
        for area in areas:
            ids = face_uuid(area)
            candidates = ids | local_ids
            if len(candidates) != 1:
                continue
            uid = next(iter(candidates))
            if uid not in cache:
                url = httpx.URL('https://api.teeinblue.com/openapi/v1/customizations/' + uid,
                                params={'include_data':'1','include_designs':'1'})
                response = get(url, headers=headers, timeout=15, follow_redirects=False)
                if response.status_code in (403, 404):
                    cache[uid] = {}
                else:
                    response.raise_for_status()
                    detail = response.json()
                    if isinstance(detail, dict) and not detail.get('uuid'):
                        detail = detail.get('data')
                    cache[uid] = detail if isinstance(detail, dict) and customization_uuid(detail.get('uuid')) == uid else {}
            detail = cache[uid]
            if not detail:
                continue
            designs = [d for d in detail.get('designs') or [] if isinstance(d, dict)]
            matches = [d for d in designs if artwork_area(d.get('key')) == artwork_area(area.get('key'))
                       and area.get('url') and d.get('url') == area['url']]
            if len(matches) != 1 or len(designs) != 1:
                # Multi-face customizations must keep their own per-area uploads and options.
                continue
            if detail.get('data'):
                existing = area.get('customization')
                area['customization'] = {**(existing if isinstance(existing, dict) else {}), 'data':detail['data']}
            if detail.get('customer_uploads') and not area.get('customer_uploads'):
                area['customer_uploads'] = detail['customer_uploads']


def refresh_customization(order_id):
    with SessionLocal() as db:
        order = db.get(Order, order_id)
        if not order or not (number := _order_number(order)):
            raise TeeinblueSellerError('A Shopify order ID is required to retrieve personalization.')
        if not settings.teeinblue_api_key or not settings.teeinblue_order_url_template:
            raise TeeinblueSellerError('The Teeinblue Seller API connection has not been configured.')
        headers = {'Authorization':'Bearer ' + settings.teeinblue_api_key, 'Accept':'application/json'}
        url = httpx.URL(_url(number)).copy_set_param('include_customization','1')
        try:
            response = httpx.get(url, headers=headers, timeout=25, follow_redirects=False)
            response.raise_for_status()
            document = _document(response.json())
            _read_face_details(document, order, headers, httpx.get)
        except (httpx.HTTPError, ValueError) as exc:
            raise TeeinblueSellerError('Could not retrieve personalization from Teeinblue. Check read access or try again.') from exc
        faces = [face for remote,item in _matched_lines(order,document) if item
                 for face in _face_sources(remote, {}).values()]
    result = merge_order(document, order_id, fulfillment_only=True)
    if result['status'] != 'merged' or not result.get('items'):
        raise TeeinblueSellerError('Could not match the personalization data to an order line item.')
    return sum(len(f.get('photos', [])) for f in faces), sum(len(f.get('fields', [])) for f in faces)


def _linked_id(remote):
    fulfiller = remote.get('fulfiller')
    value = str(fulfiller.get('fulfillment_linked_id') or '') if isinstance(fulfiller, dict) else ''
    return value if re.fullmatch(r'[1-9][0-9]{0,19}', value) else ''


def sync_seller_document(document, oid, http, *, fulfillment_only=False):
    """Read Dreamship receipts outside the order lock, then merge the matched observation."""
    from .providers import Dreamship, ProviderError
    doc = _document(document)
    receipts = {}
    if settings.dreamship_token:
        with SessionLocal() as db:
            order = db.get(Order, oid)
            if not order or not _verified_document(doc, order):
                return {'status':'unmatched_seller_order' if order else 'missing_local_order','items':0,'designs':0}
            reference = order.dispatch_reference
            matched = list(_matched_lines(order, doc))
            ds_lines = {}
            for line, item in matched:
                source, _ = _metadata(line)
                if item and (source or item.provider_hint or item.provider) == 'dreamship':
                    ds_lines[item.id] = _linked_id(line)
            numbers = set(order.airtable_shipment.numbers or []) if order.airtable_shipment else set()
            # Without a provider ID only a single, unambiguous Dreamship item can own the parcel.
            fallback = (reference and numbers and len(ds_lines) == 1 and not any(ds_lines.values())
                        and {item.id for _, item in matched if item} == {i.id for i in order.items if i.quantity > 0}
                        and all(item for _, item in matched) and not any(j.provider == 'dreamship' for j in order.jobs)
                        and not order.cancelled)
        supplier = Dreamship(http)
        try:
            if fallback:
                receipt = supplier.receipt_by_reference_and_parcel(reference, numbers)
                if receipt:
                    receipts[next(iter(ds_lines))] = receipt
        except ProviderError:
            logger.warning('Dreamship parcel lookup unavailable for local order %s', oid)
        for remote_id in {value for value in ds_lines.values() if reference and value}:
            try:
                receipt = supplier.linked_receipt(remote_id, reference)
            except ProviderError:
                logger.warning('Dreamship receipt unavailable for local order %s', oid)
                continue
            if receipt:
                receipts[remote_id] = receipt
    return merge_order(doc, oid, fulfillment_only=fulfillment_only, receipts=receipts)


def _observed_fulfillment(db, order, document, lines, *, include_artwork=False, receipts=None):
    observation = db.get(TeeinblueFulfillment, order.id)
    previous = obj(observation.lines_json, {}) if observation else {}
    merged = dict(previous)
    order_status = _fulfillment_status(document.get('tib_status'), ORDER_TIB_STATUS)
    store_status = _fulfillment_status(document.get('fulfillment_status'))
    held = store_status in ('partial', 'fulfilled', 'cancelled', 'not_eligible', 'restocked')
    for remote, item, provider in lines:
        seller_stage = _fulfillment_status(remote.get('status'), LINE_TIB_STATUS)
        ds_line = (provider or (item.provider_hint or item.provider if item else '')) == 'dreamship'
        status = seller_stage
        store_line_status = _fulfillment_status(remote.get('fulfillment_status'))
        if remote.get('is_fulfilled') is True or store_line_status == 'fulfilled':
            if status != 'cancelled':
                # is_fulfilled also becomes true when Teeinblue sends a job to Dreamship.
                status = ('sent' if ds_line and seller_stage != 'fulfilled' else 'fulfilled')
        elif store_line_status in ('partial', 'cancelled', 'not_eligible', 'restocked'):
            if FULFILLMENT_RANK[store_line_status] > FULFILLMENT_RANK[status]:
                status = store_line_status
        raw_number = remote.get('tracking_number')
        number = str(raw_number).strip()[:180] if isinstance(raw_number, (str, int)) else ''
        url = safe_http_url(remote.get('tracking_url'))
        carrier = str(remote.get('shipment_carrier') or '').strip()[:100]
        held = held or FULFILLMENT_RANK[status] >= FULFILLMENT_RANK['sending'] or bool(number or url)
        remote_id = str(remote.get('id') or '')
        if not remote_id and not item:
            continue
        key = 'tib:' + remote_id if remote_id else 'local:' + str(item.id)
        old = merged.get(key, {})
        old_stage = old.get('status')
        if ds_line and old_stage == 'fulfilled' and not old.get('seller_stage'):
            old_stage = 'sent'  # Legacy rows folded is_fulfilled into the shipping milestone.
        if FULFILLMENT_RANK.get(old_stage, 0) > FULFILLMENT_RANK[status]:
            status = old_stage
        # A replacement tracking number starts a new shipment record. Missing
        # fields on later snapshots do not erase previously seen tracking.
        tracking = dict(old.get('tracking', {}))
        from .fulfillment_times import capture
        if number and provider:
            capture(db, order.id, provider, remote, number, 'Teeinblue')
        if number or url:
            tracking_key = number or url
            last = tracking.get(tracking_key, {})
            tracking[tracking_key] = {
                **last,
                'number': number or last.get('number', ''),
                'url': url or last.get('url', ''),
                'carrier': carrier or last.get('carrier', ''),
            }
        merged[key] = {
            **({'is_reprint':True} if remote.get('is_reprint') is True or old.get('is_reprint') else {}),
            'item_id': item.id if item else old.get('item_id'),
            'sku': str(remote.get('platform_sku') or (item.sku if item else '') or '')[:250],
            'title': str(remote.get('title') or (item.title if item else '') or '')[:200],
            'provider': provider or old.get('provider', ''),
            'status': status,
            'tracking': tracking,
        }
        if ds_line:
            if FULFILLMENT_RANK.get(old.get('seller_stage'), 0) > FULFILLMENT_RANK[seller_stage]:
                seller_stage = old['seller_stage']
            merged[key]['seller_stage'] = seller_stage
            linked_id = _linked_id(remote)
            saved = old.get('dreamship_receipt', {})
            if linked_id and saved.get('id') != linked_id:
                saved = {}
            fresh = (receipts or {}).get(linked_id or (item.id if item else None))
            if fresh:
                # One store order may contain multiple distinct Dreamship orders.
                # Keep receipt acceptance scoped to its parcel when several receipts exist.
                from .fulfillment_times import event_times, record
                for parcel in fresh.get('parcels', []):
                    tracking_id = str(parcel.get('number') or '').strip().upper()[:180]
                    if tracking_id:
                        capture(db, order.id, 'dreamship', parcel, tracking_id, 'Dreamship receipt')
                        if accepted := event_times(fresh).get('accepted'):
                            record(db, order.id, 'dreamship', tracking_id, 'accepted', accepted, 'Dreamship receipt')
                from .order_status import milestone
                levels = {'': 0, 'sent': 1, 'shipped': 2, 'delivered': 3, 'canceled': 4}
                if levels[milestone(fresh['status'], fresh['parcels'])] >= levels[milestone(saved.get('status'), saved.get('parcels', []))]:
                    saved = fresh
            if saved:
                merged[key]['provider'] = 'dreamship'
                merged[key]['dreamship_receipt'] = saved
                for parcel in saved['parcels']:
                    prior = tracking.get(parcel['number'], {})
                    tracking[parcel['number']] = {**prior, **{k:v for k,v in parcel.items() if v},
                                                   'source': 'Dreamship'}
        if item:
            old_faces = old.get('face_sources', {}) if old.get('item_id') == item.id else {}
            faces = _face_sources(remote, old_faces)
            if faces:
                merged[key]['face_sources'] = faces
            fields = (customer_fields(remote['properties']) if isinstance(remote.get('properties'), (dict, list))
                      else old.get('customer_fields', []))
            if fields:
                merged[key]['customer_fields'] = fields
            local_fields = customer_fields(obj(item.properties_json, []))
            old_extra = [f for f in old.get('customer_fields', []) if f not in local_fields]
            new_extra = [f for f in fields if f not in local_fields]
            if new_extra != old_extra and item.reviewed:
                if not order.cancelled and item.remaining > 0 and not held and not any(j.status != 'ready' for j in order.jobs):
                    record_rework(db, item)
                    item.reviewed = False
                    item.review_signature = ''
        elif old.get('customer_fields'):
            merged[key]['customer_fields'] = old['customer_fields']
        if include_artwork and remote_id and item is None and not remote.get('deleted_at'):
            files = _designs(remote)
            if files:
                merged[key]['unassigned_files'] = files
        elif not include_artwork and old.get('unassigned_files') and item is None:
            merged[key]['unassigned_files'] = old['unassigned_files']
    if order_status == 'unknown':
        order_status = store_status
    if order_status == 'unknown' and not merged and not held:
        return False, 0
    if observation is None:
        observation = TeeinblueFulfillment(order_id=order.id)
        db.add(observation)
    old_status = observation.status or 'unknown'
    if FULFILLMENT_RANK[old_status] > FULFILLMENT_RANK[order_status]:
        order_status = old_status
    held = held or bool(observation.blocks_dispatch) or FULFILLMENT_RANK[order_status] >= FULFILLMENT_RANK['sending']
    changed = previous != merged or old_status != order_status or bool(observation.blocks_dispatch) != held
    observation.status = order_status
    observation.blocks_dispatch = held
    observation.lines_json = j(merged)
    observation.checked_at = datetime.now(timezone.utc)
    if changed:
        db.add(Activity(order_id=order.id, actor='teeinblue', event='fulfillment_sync',
                        detail='Synced the current status and tracking from Teeinblue.'))
    return changed, sum(bool(x['tracking']) for x in merged.values())

def _designs(remote: dict):
    result=[];seen=set()
    pairs=[]
    for key in ('design_urls','order_design_urls','designs','print_files','print_areas','artworks'):
        value=remote.get(key)
        if isinstance(value,list):
            pairs.extend((key,item) for item in value)
        elif isinstance(value,dict):
            pairs.extend((str(name),item) for name,item in value.items())
        elif isinstance(value,str):
            pairs.append((key,value))
    for section,entry in pairs:
        if isinstance(entry,str):
            url=safe_http_url(entry);area=section
        elif isinstance(entry,dict):
            url=safe_http_url(_get(entry,'url','design_url','print_url','file_url'))
            area=_get(entry,'print_area','printarea_key','key','position','name') or section
        else:
            continue
        identity = (str(area)[:80], url)
        if url and identity not in seen:
            seen.add(identity);result.append({'key':identity[0],'url':url})
    return result[:20]

def _metadata(remote: dict):
    part=_get(remote,'fulfillment','fulfillment_info','product_base','productBase')
    if not isinstance(part,dict):
        part={}
    fulfiller=_get(remote,'fulfiller')
    vendor=_get(part,'provider','fulfillment_provider','fulfillment_provider_name','name')
    if not vendor and isinstance(fulfiller,dict):
        vendor=_get(fulfiller,'name','slug','provider','provider_name','fulfillment_provider')
    vendor=vendor or _get(remote,'fulfillment_provider','print_provider','provider','fulfiller')
    if isinstance(vendor,dict):
        vendor=_get(vendor,'name','slug','provider','provider_name')
    vendor=str(vendor or '').strip().lower()
    provider=vendor if vendor in PROVIDERS else ''
    fields={
        'catalog_id':('catalog_id','catalogId'),
        'product_id':('product_id','productId'),
        'variant_id':('variant_id','variantId'),
        'blueprint_id':('blueprint_id','blueprintId'),
        'print_provider_id':('print_provider_id','printProviderId'),
        'printarea_key':('printarea_key','printAreaKey'),
        'maker_location':('made_in_location','maker_location'),
        'product_location':('product_location',),
    }
    meta={}
    for field, keys in fields.items():
        value=_get(part,*keys)
        if value is None: value=_get(remote,*keys)
        if isinstance(value,(str,int)) and str(value).strip():
            meta[field]=str(value).strip()[:150]
    return provider,meta

def merge_order(document: dict, order_id: int, *, fulfillment_only=False, receipts=None) -> dict:
    """Merge only exact matched seller order. Preserve staff decisions and supplier snapshots."""
    document=_document(document)
    with SessionLocal.begin() as db:
        order=db.get(Order,order_id,with_for_update=True)
        if order is None:
            return {'status':'missing_local_order','items':0,'designs':0}
        if not _verified_document(document,order):
            return {'status':'unmatched_seller_order','items':0,'designs':0}
        if fulfillment_only:
            used = set()
            matched = []
            for remote, item in _matched_lines(order, document):
                if item is not None:
                    used.add(item.id)
                provider, _ = _metadata(remote)
                if item is not None and provider:
                    item.provider_hint = provider
                matched.append((remote, item, provider))
            updated, tracking_lines = _observed_fulfillment(db, order, document, matched, receipts=receipts)
            return {'status':'merged', 'items':len(used), 'designs':0, 'address':False,
                    'fulfillment_updated':updated, 'tracking_lines':tracking_lines}
        changed=False;matched_count=0;design_count=0;recovered_design_items=0
        new_address=_shipping(document)
        if new_address:
            old_address=obj(order.shipping_json,{})
            if not isinstance(old_address,dict):old_address={}
            merged={**old_address}
            required=('address1','city','zip','countryCodeV2')
            replace_address = all(new_address.get(k) for k in required) and not all(old_address.get(k) for k in required)
            old_name, new_name = recipient_name(old_address), recipient_name(new_address)
            phone = new_address.pop('phone','')
            same_recipient = not (old_name and new_name and old_name != new_name)
            conflicting_destination = any(old_address.get(k) and new_address.get(k)
                and old_address[k] != new_address[k] for k in ('address1','address2','zip'))
            if replace_address:
                # Replace an unstructured Airtable address with verified Seller shipping fields.
                if not same_recipient:
                    for key in ('phone','phone_number','phoneNumber','shipping_phone','order_contact_phone','phone_source'):
                        merged.pop(key,None)
                merged.update(new_address)
            else:
                for key,value in new_address.items():
                    if not merged.get(key):merged[key]=value
            if phone and (replace_address or (same_recipient and not conflicting_destination)):
                new_address['phone'] = phone
                if replace_address or not old_address.get('phone') or old_address.get('phone_source')=='teeinblue':
                    merged.update(phone=phone,phone_source='teeinblue')
            if merged != old_address:
                order.shipping_json=j(merged);changed=True
                for line in order.items:
                    record_rework(db, line)
                    line.reviewed=False
                    line.review_signature=''
            if order.customer_id and all(new_address.get(k) for k in required):
                from .models import Customer
                customer=db.get(Customer,order.customer_id)
                if customer:
                    old_customer=obj(customer.address_json,{})
                    if not isinstance(old_customer,dict):old_customer={}
                    if not all(old_customer.get(k) for k in required):
                        customer.address_json=j({**old_customer,**new_address})
        fulfillment_lines = []
        for remote, item in _matched_lines(order, document):
            provider,meta=_metadata(remote)
            fulfillment_lines.append((remote,item,provider))
            if item is None:
                continue
            matched_count+=1
            files=_designs(remote)
            if files:
                previous_files = obj(item.designs_json, [])
                if not previous_files:
                    recovered_design_items += 1
                if j(files)!=j(previous_files):
                    item.designs_json=j(files)
                    record_rework(db, item)
                    item.reviewed=False
                    item.review_signature=''
                    changed=True
                design_count+=1
            if provider:
                item.provider_hint=provider
            # A suggestion from Seller API never silently replaces staff-approved provider.
            # Only fill empty catalog fields; no mapping bypass and no automatic approval.
            for key,value in meta.items():
                if key == 'printarea_key' and getattr(item,key)=='front' and not item.reviewed:
                    # 'front' is the model default. Only replace when source explicitly gives key.
                    if value != 'front':
                        setattr(item,key,value)
                        item.reviewed=False;item.review_signature='';changed=True
                elif not getattr(item,key):
                    setattr(item,key,value)
                    record_rework(db, item)
                    item.reviewed=False;item.review_signature='';changed=True
        if changed:
            for job in order.jobs:
                if job.status in FINAL_OR_SENT:
                    job.needs_attention=True
                    job.last_error='Source detail changed after supplier release: reconcile without resubmitting.'
        if changed or matched_count:
            db.add(Activity(order_id=order.id,actor='teeinblue',event='enrich',
                            detail='Seller API enrichment; staff QA and dispatch remain manual'))
        fulfillment_changed,tracking_lines=_observed_fulfillment(db,order,document,fulfillment_lines,include_artwork=True,receipts=receipts)
        return {'status':'merged','items':matched_count,'designs':design_count,'recovered_design_items':recovered_design_items,'address':bool(new_address),
                'fulfillment_updated':fulfillment_changed,'tracking_lines':tracking_lines}

def _schema_outline(payload):
    """Return API property NAMES only, with no customer/order values or URLs."""
    document = _document(payload)
    def names(data):
        return sorted(str(k)[:80] for k in data.keys())[:80] if isinstance(data, dict) else []
    def nested(data, options):
        if not isinstance(data, dict):
            return []
        for key in options:
            value = data.get(key)
            if isinstance(value, dict):
                return names(value)
        return []
    lines = _lines(document)
    item = lines[0] if lines else {}
    result = {'envelope':names(payload), 'order':names(document),
              'order_shipping':nested(document, ('shipping_address','shippingAddress','recipient','shipping','address')),
              'order_customer':nested(document, ('customer','customer_info','customerInfo')),
              'order_fulfillment':nested(document, ('fulfillment','fulfillment_info','fulfillmentInfo')),
              'first_line':names(item),
              'line_fulfillment':nested(item, ('fulfiller','fulfillment','fulfillment_info','fulfillmentInfo')),
              'line_fulfiller_type':type(item.get('fulfiller')).__name__ if isinstance(item,dict) else 'none',
              'line_variant':nested(item, ('variant',)),
              'line_print_area_entry':names(next((v for v in item.get('print_areas',[]) if isinstance(v,dict)),{})) if isinstance(item,dict) and isinstance(item.get('print_areas'),list) else [],
              'line_product_base':nested(item, ('product_base','productBase','product','base')),
              'line_shipping':nested(item, ('shipping_address','shippingAddress','recipient')),
              'line_design_entry':[]}
    if isinstance(item,dict):
        for key in ('design_urls','order_design_urls','designs','print_files','print_areas','artworks'):
            value = item.get(key)
            first = value[0] if isinstance(value,list) and value else None
            if isinstance(first,dict):
                result['line_design_entry'] = names(first)
                break
    return result


def backfill_teeinblue_fulfillment(client=None):
    """Use the documented Shopify orders list to avoid one API call per order."""
    if not settings.teeinblue_api_key:
        return {'status':'missing_api_key','checked':0,'matched':0}
    with SessionLocal() as db:
        missing = {
            number: order.id for order in db.scalars(
                select(Order).where(~Order.teeinblue_fulfillment.has()))
            if (number := _order_number(order))
        }
    initial_count = len(missing)
    headers = {'Authorization': 'Bearer ' + settings.teeinblue_api_key, 'Accept':'application/json'}
    params = {'platform':'shopify', 'per_page':100}
    cursors = set()
    checked = matched = updated = tracking = 0
    http = client or httpx.Client(timeout=20, follow_redirects=False)
    try:
        for _ in range(20):
            if not missing:
                break
            try:
                response = http.get('https://api.teeinblue.com/openapi/v1/orders',
                                    headers=headers, params=params)
            except httpx.HTTPError as exc:
                raise TeeinblueSellerError('seller_list_network_error') from exc
            if response.status_code != 200:
                raise TeeinblueSellerError('seller_list_http_' + str(response.status_code))
            try:
                page = response.json()
            except ValueError as exc:
                raise TeeinblueSellerError('seller_list_invalid_json') from exc
            if not isinstance(page, dict) or not isinstance(page.get('data'), list) or not isinstance(page.get('meta'), dict):
                raise TeeinblueSellerError('seller_list_invalid_schema')
            for document in page['data']:
                if not isinstance(document, dict) or document.get('test_order') is True:
                    continue
                number = _shopify_id(document.get('platform_order_id'))
                if number not in missing:
                    continue
                checked += 1
                result = merge_order(document, missing[number], fulfillment_only=True)
                if result['status'] != 'merged':
                    continue
                matched += 1
                updated += int(result['fulfillment_updated'])
                tracking += result['tracking_lines']
                del missing[number]
            cursor = page['meta'].get('next_cursor')
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors:
                raise TeeinblueSellerError('seller_list_invalid_cursor')
            cursors.add(cursor)
            params['cursor'] = cursor
    finally:
        if client is None:
            http.close()
    return {'status':'ok','checked':checked,'matched':matched,
            'fulfillment_updated':updated,'tracking_lines':tracking,
            'scan_complete':not missing,'remaining':len(missing),'initial_count':initial_count}


ARTWORK_ATTEMPT_PREFIX = 'teeinblue_artwork_attempt_'


def _priority_artwork_orders(db, limit):
    """Reserve a few reads for missing designs; rotate retries when Seller still has no file."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=4)).isoformat()
    attempt_key = ARTWORK_ATTEMPT_PREFIX + cast(Order.id, String)
    outstanding = select(Item.order_id).where(Item.id.in_(review_lines('missing_files')))
    return db.scalars(select(Order.id)
        .outerjoin(State, State.key == attempt_key)
        .where(Order.id.in_(outstanding),
               State.value.is_(None) | (State.value < cutoff))
        .order_by(State.value.asc().nulls_first(), Order.id.desc()).limit(limit)).all()


def sync_teeinblue(max_orders=10, client=None, *, initial_backfill=False, missing_lines_only=False):
    if not settings.teeinblue_api_key:
        return {'status':'missing_api_key','checked':0,'matched':0}
    if not settings.teeinblue_order_url_template:
        return {'status':'missing_verified_seller_endpoint','checked':0,'matched':0}
    # Validate endpoint before any API calls, using no customer/order data.
    _url('123456')
    cursor_key = 'teeinblue_tracking_cursor' if missing_lines_only else 'teeinblue_fulfillment_cursor'
    with SessionLocal() as db:
        state = db.get(State, cursor_key)
        cursor = int(state.value) if state and state.value.isdigit() else 0
        limit = max(1, min(500 if initial_backfill else 25, max_orders))
        priority = []
        if not initial_backfill and not missing_lines_only and limit > 1:
            priority = _priority_artwork_orders(db, min(5, limit // 2))
        regular_limit = limit - len(priority)
        query = select(Order.id).order_by(Order.id).limit(regular_limit + 1)
        if priority:
            query = query.where(Order.id.not_in(priority))
        if missing_lines_only:
            query = query.where(Order.teeinblue_fulfillment.has(TeeinblueFulfillment.lines_json == '{}'))
        ids = db.scalars(query.where(Order.id > cursor)).all()
        if not ids and not missing_lines_only:
            cursor = 0
            ids = db.scalars(query).all()
    batch = priority + ids[:regular_limit]
    if not batch:
        return {'status':'ok' if missing_lines_only else 'no_orders',
                'checked':0,'matched':0,'scan_complete':True}
    advanced = cursor
    priority_attempts = []
    recovered_priority_items = 0
    started = monotonic()
    checked=0;matched=0;designs=0;addresses=0;notfound=0;skipped=0
    fulfillment_updated=0;tracking_lines=0
    diagnostic = None
    http=client or httpx.Client(timeout=20,follow_redirects=False)
    next_read = started
    paused_for_rate_limit = False
    try:
        for oid in batch:
            is_priority = oid in priority
            if initial_backfill and monotonic() - started > 245:
                break
            if missing_lines_only and client is None:
                sleep(max(0, next_read - monotonic()))
                next_read = monotonic() + 1.1
            with SessionLocal() as db:
                order=db.get(Order,oid)
                number=_order_number(order) if order is not None else ''
            if is_priority:
                priority_attempts.append(oid)
            if not number:
                skipped+=1
                if not is_priority:
                    advanced=oid
                continue
            try:
                detail_url = _url(number)
                if not initial_backfill:
                    detail_url = str(httpx.URL(detail_url).copy_set_param('include_customization','1'))
                response=http.get(detail_url,
                    headers={'Authorization':'Bearer '+settings.teeinblue_api_key,
                             'Accept':'application/json'})
            except httpx.HTTPError as exc:
                raise TeeinblueSellerError('seller_network_error') from exc
            checked+=1
            if response.status_code==404:
                notfound+=1
                if not is_priority:
                    advanced=oid
                continue
            if response.status_code in (401,403):
                raise TeeinblueSellerError('seller_auth_or_scope_denied')
            if response.status_code==429:
                if missing_lines_only:
                    paused_for_rate_limit = True
                    break
                raise TeeinblueSellerError('seller_rate_limited')
            if response.status_code!=200:
                raise TeeinblueSellerError('seller_http_'+str(response.status_code))
            try:
                result=response.json()
            except ValueError as exc:
                raise TeeinblueSellerError('seller_invalid_json') from exc
            if diagnostic is None and os.getenv('TEEINBLUE_SCHEMA_DIAGNOSTICS','').lower()=='true':
                diagnostic = _schema_outline(result)
            applied=sync_seller_document(result,oid,http,fulfillment_only=initial_backfill)
            if applied['status']=='merged':
                matched+=1;designs+=applied['designs'];addresses+=int(applied['address'])
                fulfillment_updated+=int(applied['fulfillment_updated']);tracking_lines+=applied['tracking_lines']
                if is_priority:
                    recovered_priority_items += applied['recovered_design_items']
            else:
                skipped+=1
            if not is_priority:
                advanced=oid
    finally:
        if client is None:
            http.close()
        if priority_attempts:
            with SessionLocal.begin() as db:
                stamp = datetime.now(timezone.utc).isoformat()
                for oid in priority_attempts:
                    db.merge(State(key=ARTWORK_ATTEMPT_PREFIX + str(oid), value=stamp))
        if advanced != cursor:
            with SessionLocal.begin() as db:
                state = db.get(State, cursor_key)
                if state is None:
                    db.add(State(key=cursor_key,value=str(advanced)))
                else:
                    state.value = str(advanced)
    summary={'status':'seller_rate_limited' if paused_for_rate_limit else 'ok',
             'checked':checked,'matched':matched,'design_items':designs,
             'addresses_seen':addresses,'not_found':notfound,'unmatched':skipped,
             'fulfillment_updated':fulfillment_updated,'tracking_lines':tracking_lines,
             'priority_artwork_checked':len(priority_attempts),
             'priority_design_items_recovered':recovered_priority_items,
             'scan_complete':len(ids) <= regular_limit and (not ids or advanced == ids[-1])}
    if diagnostic is not None:
        summary['schema_keys_only']=diagnostic
    return summary
