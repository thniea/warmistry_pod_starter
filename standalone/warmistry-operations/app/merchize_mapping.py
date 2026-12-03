"""Verify a Teeinblue Product Base against Merchize before publishing its Shopify SKU rules."""
import json
from sqlalchemy import select
from .merchize import ARTWORK_FIELDS, Merchize
from .models import Activity, DirectSku, Item, Mapping, State
from .source_routing import (CATALOG, REPORT, approval_fields, assign_source, directory,
                             observed_providers, store_directory, variant_profile)
from .teeinblue_crosswalk import parse_shopify_campaign_sku


def save_base(db, actor, payload, supplier=None):
    base = payload['base']
    if base.get('provider') != 'merchize' or not isinstance(payload['skus'], list):
        raise ValueError('A verified Merchize Product Base and its Shopify SKUs are required.')
    routes = directory([base])
    skus = payload['skus']
    if not skus or len(skus) > 250 or len(skus) != len(set(skus)):
        raise ValueError('The list of Shopify SKUs is empty, duplicated, or too large.')
    if not all(len(a) == 6 and str(a[0]).isdigit() and a[1] in ARTWORK_FIELDS and
               all(isinstance(n, int) and 0 < n <= 100000 for n in a[3:]) for a in base['areas']):
        raise ValueError('Check the Teeinblue print area ID, key, width, height and DPI.')
    catalog = (supplier or Merchize()).catalog(base['code'])
    variants = catalog.get('variants') or []
    existing_routes = db.get(State, CATALOG, with_for_update=True)
    current = json.loads(existing_routes.value) if existing_routes else {}
    selected_routes = {}
    for sku in sorted(skus):
        vid = (parse_shopify_campaign_sku(sku) or {}).get('tib_variant_id')
        route = routes.get(vid)
        if not route or not route['areas'] or len(route['areas']) != len(set(route['areas'])):
            raise ValueError('A Shopify SKU or print area does not match the source base.')
        if vid in current and (current[vid].get('changed') or current[vid]['spec'] != route['spec']):
            raise ValueError('A source specification has changed. Reconcile the existing mapping.')
        matches = [v for v in variants if v.get('sku') == route['fulfilled'] and v.get('_id')]
        if len(matches) != 1:
            raise ValueError('The Merchize API did not verify the exact variant SKU ' + route['fulfilled'])
        expected = DirectSku(shopify_sku=sku, provider='merchize', teeinblue_product_base_id=route['base'],
                             teeinblue_variant_id=vid, provider_variant_id=str(matches[0]['_id']),
                             fulfillment_catalog_id=route['catalog'], fulfilled_sku=route['fulfilled'],
                             printarea_keys_json=json.dumps(route['areas']), maker_location='', product_location='',
                             confirmed=True, confirmed_by=actor.id)
        direct = db.get(DirectSku, sku, with_for_update=True)
        if direct and variant_profile(direct) != variant_profile(expected):
            raise ValueError('A different supplier mapping already exists for ' + sku)
        fields = approval_fields(expected)
        rule = db.get(Mapping, sku, with_for_update=True)
        if rule and any(getattr(rule, k) != v for k, v in fields.items()):
            raise ValueError('A different SKU rule already exists for ' + sku)
        if not rule:
            db.add(Mapping(sku=sku, **fields))
        if not direct:
            db.add(expected)
        elif not direct.confirmed:
            direct.confirmed = True
            direct.confirmed_by = actor.id
        selected_routes[vid] = route
    db.flush()
    store_directory(db, selected_routes, partial=True)
    for item in db.scalars(select(Item).where(Item.sku.in_(skus)).with_for_update()):
        order = item.order
        protected = bool(order.jobs) or order.cancelled or order.fulfillment == 'FULFILLED' or bool(
            order.teeinblue_fulfillment and order.teeinblue_fulfillment.blocks_dispatch)
        vid = parse_shopify_campaign_sku(item.sku)['tib_variant_id']
        assign_source(db, item, selected_routes[vid], observed_providers(order).get(item.id, ''), protected)
    report = db.get(State, REPORT, with_for_update=True)
    if report:
        counts = json.loads(report.value)
        all_routes = db.info[CATALOG]
        counts.update(bases=len({r['base'] for r in all_routes.values()}), variants=len(all_routes))
        report.value = json.dumps(counts)
    db.add(Activity(actor=str(actor.id), event='mapping_approved',
                    detail='Merchize Product Base ' + str(base['base']) + ' · ' + ', '.join(skus)))
    return len(skus)
