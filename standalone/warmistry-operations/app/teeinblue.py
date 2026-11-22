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
from urllib.parse import quote, urlsplit
import httpx
from sqlalchemy import select
from .config import settings
from .db import SessionLocal
from .ingestion import j, obj, safe_http_url
from .models import Order, Item, Job, State, Activity

logger = logging.getLogger(__name__)
PROVIDERS = {'printify', 'printway', 'dreamship'}
FINAL_OR_SENT = {'sending', 'uncertain', 'submitted', 'production', 'shipped', 'cancelled'}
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
        'phone':('phone','phone_number')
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

def _line_matches(order: Order, remote: dict, used: set[int]):
    # Use a verifiable line ID or unique exact SKU + variant. Never use array index.
    raw_id = _get(remote,'shopify_line_item_id','shopifyLineItemId','platform_line_item_id')
    if raw_id:
        raw_id=str(raw_id)
        matches=[x for x in order.items if str(x.shopify_id)==raw_id or
                 str(x.shopify_id).endswith('/'+raw_id)]
        if len(matches)==1 and matches[0].id not in used:
            return matches[0]
        return None
    sku=_get(remote,'sku','variant_sku','variantSku')
    if isinstance(remote.get('variant'),dict) and not sku:
        sku=remote['variant'].get('sku')
    if not isinstance(sku,str) or not sku.strip():
        return None
    choices=[x for x in order.items if x.sku and x.sku.strip()==sku.strip() and x.id not in used]
    variant=_get(remote,'variant_title','variantTitle','variant_name')
    if isinstance(variant,str) and variant.strip():
        choices=[x for x in choices if x.variant.strip()==variant.strip()]
    return choices[0] if len(choices)==1 else None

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
        if url and url not in seen:
            seen.add(url);result.append({'key':str(area)[:80],'url':url})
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

def merge_order(document: dict, order_id: int) -> dict:
    """Merge only exact matched seller order. Preserve staff decisions and supplier snapshots."""
    document=_document(document)
    with SessionLocal.begin() as db:
        order=db.get(Order,order_id)
        if order is None:
            return {'status':'missing_local_order','items':0,'designs':0}
        if not _verified_document(document,order):
            return {'status':'unmatched_seller_order','items':0,'designs':0}
        changed=False;matched_count=0;design_count=0;used=set()
        new_address=_shipping(document)
        if new_address:
            old_address=obj(order.shipping_json,{})
            if not isinstance(old_address,dict):old_address={}
            merged={**old_address}
            required=('address1','city','zip','countryCodeV2')
            if all(new_address.get(k) for k in required) and not all(old_address.get(k) for k in required):
                # Replace an unstructured Airtable address with verified Seller shipping fields.
                merged.update(new_address)
            else:
                for key,value in new_address.items():
                    if not merged.get(key):merged[key]=value
            if merged != old_address:
                order.shipping_json=j(merged);changed=True
            if order.customer_id and all(new_address.get(k) for k in required):
                from .models import Customer
                customer=db.get(Customer,order.customer_id)
                if customer:
                    old_customer=obj(customer.address_json,{})
                    if not isinstance(old_customer,dict):old_customer={}
                    if not all(old_customer.get(k) for k in required):
                        customer.address_json=j({**old_customer,**new_address})
        for remote in _lines(document):
            item=_line_matches(order,remote,used)
            if item is None:
                continue
            used.add(item.id);matched_count+=1
            files=_designs(remote)
            if files:
                if j(files)!=j(obj(item.designs_json,[])):
                    item.designs_json=j(files)
                    item.reviewed=False
                    item.review_signature=''
                    changed=True
                design_count+=1
            provider,meta=_metadata(remote)
            if provider and not item.provider_hint:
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
                    item.reviewed=False;item.review_signature='';changed=True
        if changed:
            for job in order.jobs:
                if job.status in FINAL_OR_SENT:
                    job.needs_attention=True
                    job.last_error='Source detail changed after supplier release: reconcile without resubmitting.'
        if changed or matched_count:
            db.add(Activity(order_id=order.id,actor='teeinblue',event='enrich',
                            detail='Seller API enrichment; staff QA and dispatch remain manual'))
        return {'status':'merged','items':matched_count,'designs':design_count,'address':bool(new_address)}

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

def sync_teeinblue(max_orders=10, client=None):
    if not settings.teeinblue_api_key:
        return {'status':'missing_api_key','checked':0,'matched':0}
    if not settings.teeinblue_order_url_template:
        return {'status':'missing_verified_seller_endpoint','checked':0,'matched':0}
    # Validate endpoint before any API calls, using no customer/order data.
    _url('123456')
    with SessionLocal() as db:
        ids=db.scalars(select(Order.id).order_by(Order.source_updated.desc())).all()
        state=db.get(State,'teeinblue_cursor')
        index=int(state.value) if state and str(state.value).isdigit() else 0
    if not ids:
        return {'status':'no_orders','checked':0,'matched':0}
    if index >= len(ids):index=0
    batch=ids[index:index+max(1,min(25,max_orders))]
    if not batch:
        batch=ids[:max(1,min(25,max_orders))]
        index=0
    checked=0;matched=0;designs=0;addresses=0;notfound=0;skipped=0
    diagnostic = None
    http=client or httpx.Client(timeout=20,follow_redirects=False)
    try:
        for oid in batch:
            with SessionLocal() as db:
                order=db.get(Order,oid)
                number=_order_number(order) if order is not None else ''
            if not number:
                skipped+=1;continue
            try:
                response=http.get(_url(number),
                    headers={'Authorization':'Bearer '+settings.teeinblue_api_key,
                             'Accept':'application/json'})
            except httpx.HTTPError as exc:
                raise TeeinblueSellerError('seller_network_error') from exc
            checked+=1
            if response.status_code==404:
                notfound+=1;continue
            if response.status_code in (401,403):
                raise TeeinblueSellerError('seller_auth_or_scope_denied')
            if response.status_code==429:
                raise TeeinblueSellerError('seller_rate_limited')
            if response.status_code!=200:
                raise TeeinblueSellerError('seller_http_'+str(response.status_code))
            try:
                result=response.json()
            except ValueError as exc:
                raise TeeinblueSellerError('seller_invalid_json') from exc
            if diagnostic is None and os.getenv('TEEINBLUE_SCHEMA_DIAGNOSTICS','').lower()=='true':
                diagnostic = _schema_outline(result)
            applied=merge_order(result,oid)
            if applied['status']=='merged':
                matched+=1;designs+=applied['designs'];addresses+=int(applied['address'])
            else:
                skipped+=1
        # Bounded progress across cron runs, with periodic refresh for late print files.
        with SessionLocal.begin() as db:
            idx=index+len(batch)
            state=db.get(State,'teeinblue_cursor')
            if state is None:db.add(State(key='teeinblue_cursor',value=str(idx)))
            else:state.value=str(idx)
    finally:
        if client is None:http.close()
    summary={'status':'ok','checked':checked,'matched':matched,'design_items':designs,
             'addresses_seen':addresses,'not_found':notfound,'unmatched':skipped}
    if diagnostic is not None:
        summary['schema_keys_only']=diagnostic
    return summary
