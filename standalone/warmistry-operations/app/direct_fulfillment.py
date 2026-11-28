"""Preflight for direct print-provider orders. No supplier API calls or side effects.

Supplier payloads must never be based on Teeinblue variant IDs alone. Printway
requires separately verified supplier SKU, supplier variant and factory location.
"""
from __future__ import annotations
import os,re
from sqlalchemy import select
from .models import Order,Item,Job,DirectSku
from .ingestion import obj,signature,shipping_phone
from .providers import ProviderError,validated_artworks
from .source_routing import get_routes, source_for, observed_providers
from .config import settings
from .ai_artwork import selected_are_current
from .dispatch_policy import policy, separation_error

PROVIDERS=('printway','dreamship','merchize')

def live_dispatch_enabled(db=None):
    return policy(db).live_enabled

def check(order:Order, provider:str, db, actor_id=None, rules=None, *, require_review=True):
    rules = rules or policy(db)
    errors=[];notices=[];rows=[]
    if provider not in PROVIDERS:
        return {'ok':False,'errors':['Invalid provider'],'notices':[],'items':[],'live_enabled':False}
    if not order.dispatch_reference:errors.append('A Shopify order number is required for dispatch.')
    if order.cancelled:errors.append('The order was cancelled')
    if order.payment!='PAID':errors.append('Full payment has not been confirmed')
    if order.fulfillment not in ('UNFULFILLED',''):
        errors.append('The fulfillment status is not UNFULFILLED. Check for a previous submission.')
    observation=order.teeinblue_fulfillment
    if observation and observation.blocks_dispatch:
        errors.append('Teeinblue reports that dispatch is in progress, the order has been processed, or reconciliation is required.')
    shipping=obj(order.shipping_json,{})
    if not isinstance(shipping,dict):shipping={}
    for key in ('address1','city','zip'):
        if not shipping.get(key):errors.append('Missing shipping address field: '+key)
    if not (shipping.get('countryCodeV2') or shipping.get('country_code') or shipping.get('country')):
        errors.append('Missing shipping country code')
    lines=[i for i in order.items if i.provider==provider and i.remaining>0]
    if not lines:errors.append('No line items are assigned to '+provider)
    jobs=db.scalars(select(Job).where(Job.order_id==order.id,Job.provider==provider)).all()
    if any(j.status!='ready' for j in jobs):
        errors.append('A dispatch already exists or is awaiting reconciliation. Duplicate submission blocked.')
    if any(j.needs_attention for j in jobs):
        errors.append('The provider order requires reconciliation')
    if separation := separation_error(lines, actor_id, rules):
        errors.append(separation)
    observed = observed_providers(order)
    for item in lines:
        start = len(errors)
        row={'sku':item.sku,'item_id':item.id,'artwork_keys':[],'reviewed':item.reviewed}
        hint=(item.provider_hint or '').strip().lower()
        route=source_for(get_routes(db),item.sku)
        if not selected_are_current(db, item, route):
            errors.append('The source data has changed since the AI design was selected. Generate a new draft or select the Teeinblue design.')
        if route and (route.get('changed') or route['provider']!=provider):
            errors.append('SKU '+item.sku+': The Teeinblue Product Base differs from the mapping. Reconciliation required.')
        if (hint and hint!=provider) or (observed.get(item.id) and observed[item.id]!=provider):
            errors.append('SKU '+item.sku+': The source provider differs from the selected mapping. Reconciliation required.')
        if item.remaining<1:errors.append('This item has no units left to send')
        try:arts=validated_artworks(item)
        except ProviderError as exc:
            errors.append('SKU '+item.sku+': '+str(exc));arts={}
        row['artwork_keys']=sorted(arts.keys())
        if provider=='printify':
            if not (item.blueprint_id.isdigit() and item.print_provider_id.isdigit()
                    and item.variant_id.isdigit()):
                errors.append('SKU '+item.sku+': Missing Printify Blueprint, Print Provider, or Variant ID')
        elif provider=='dreamship':
            mapping=db.get(DirectSku,item.sku) if item.sku else None
            if not mapping or not mapping.confirmed or mapping.provider!='dreamship':
                errors.append('SKU '+item.sku+': The direct Dreamship SKU mapping requires approval')
            else:
                if not item.variant_id.isdigit() or item.variant_id!=mapping.provider_variant_id:
                    errors.append('SKU '+item.sku+': The Dreamship Item Variant ID differs from the verified mapping')
                expected=obj(mapping.printarea_keys_json,[])
                if not isinstance(expected,list) or not expected or set(expected)!=set(arts):
                    errors.append('SKU '+item.sku+': The Dreamship print areas differ from the approved mapping')
        elif provider=='merchize':
            from .source_routing import matches_source
            from .ingestion import safe_http_url
            mapping = db.get(DirectSku, item.sku)
            if (not route or not mapping or not mapping.confirmed or not matches_source(mapping, route)
                    or item.variant_id != mapping.provider_variant_id or set(arts) != set(route['areas'])):
                errors.append('SKU '+item.sku+': Check the approved Merchize variant and print areas.')
            if not safe_http_url(item.preview_url):
                errors.append('SKU '+item.sku+': Merchize requires a product preview.')
        elif provider=='printway':
            mapping=db.get(DirectSku,item.sku) if item.sku else None
            if not mapping or not mapping.confirmed or mapping.provider!='printway':
                errors.append('SKU '+item.sku+': The direct Printway SKU mapping requires approval')
            else:
                if not (mapping.fulfilled_sku and mapping.provider_variant_id and
                        mapping.maker_location):
                    errors.append('SKU '+item.sku+': Missing Fulfilled SKU, Printway Variant ID, or production location')
                if item.variant_id!=mapping.provider_variant_id:
                    errors.append('SKU '+item.sku+': The order variant ID differs from the verified Printway ID')
                expected=obj(mapping.printarea_keys_json,[])
                if not isinstance(expected,list) or not expected:
                    errors.append('SKU '+item.sku+': Printway print areas are not configured')
                elif set(expected)!=set(arts):
                    errors.append('SKU '+item.sku+': Print files must match these sides: '+', '.join(expected))
        row['mapping_ok'] = len(errors) == start
        if require_review and (not item.reviewed or item.review_signature!=signature(item)):
            errors.append('SKU '+item.sku+': The current print file and mapping require approval')
        rows.append(row)
    if provider=='printify':
        notices.append('If this Printify shop uses automatic approval, new orders may enter production automatically.')
        if not (settings.printify_token and settings.printify_shop_id):
            errors.append('The Printify API token or Shop ID is missing from the web service')
        if not rules.test_mode and os.getenv('PRINTIFY_MANUAL_APPROVAL_CONFIRMED','').lower()!='true':
            errors.append('Confirm that Printify Order Approval is set to Manual')
    if provider=='printway':
        notices.append('Printway may charge for a new order automatically, depending on the account settings.')
        if not settings.printway_token:
            errors.append('The direct Printway API token is missing from the web service')
        from .providers import Printway
        try:Printway.configured_path('PRINTWAY_CREATE_PATH')
        except ProviderError:
            errors.append('The Printway V3 Create Order path needs verification')
    if provider=='merchize' and not (settings.merchize_base and settings.merchize_token):
        errors.append('The Merchize store URL and access token are required.')
    if provider=='dreamship':
        if not settings.dreamship_token:
            errors.append('The direct Dreamship API token is missing from the web service')
        if rules.test_mode:
            notices.append('Dreamship creates test orders only (test_order=true). They incur no charge and do not enter production.')
    if not rules.test_mode and not rules.live_enabled:
        notices.append('Live dispatch is disabled (ENABLE_LIVE_DISPATCH=false).')
    if rules.test_mode and provider!='dreamship':
        notices.append(provider.capitalize() + ' order creation is disabled in test mode.')
    return {'ok':not errors,'errors':errors,'notices':notices,'items':rows,
            'has_shipping_phone':bool(shipping_phone(shipping)),
            'live_enabled':rules.live_enabled,
            'test_mode':rules.test_mode,'provider':provider,'order_id':order.id}
