"""Teeinblue Product Base assignments and reuse of already approved supplier variants."""
from collections import Counter
import hashlib
import json
import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from .models import Activity, CatalogProvider, DirectSku, Item, Mapping, Order, State
from .teeinblue_crosswalk import parse_shopify_campaign_sku

CATALOG = 'teeinblue_product_base_directory'
REPORT = 'teeinblue_routing_report'
SUPPORTED = {'dreamship', 'printway', 'merchize'}
PROVIDERS = SUPPORTED | {'printify', 'printbelle'}


def catalog_names(db):
    if 'catalog_provider_names' not in db.info:
        names = {}
        for key, name in db.execute(select(CatalogProvider.key, CatalogProvider.name)):
            names[key] = names[name.strip().lower()] = key
        db.info['catalog_provider_names'] = names
    return db.info['catalog_provider_names']


def directory(payload, *, registered=None):
    if not isinstance(payload, list) or not 0 < len(payload) <= 5000:
        raise ValueError('Provide the Product Base list from the Teeinblue portal.')
    routes = {}
    for base in payload:
        provider = str(base['provider']).lower().strip()
        provider = (registered or {}).get(provider, provider)
        base_id = str(base['base'])
        if (provider not in PROVIDERS and provider not in (registered or {})) or not base_id.isascii() or not base_id.isdigit():
            raise ValueError('Invalid Product Base or provider name.')
        if not isinstance(base['areas'], list) or not isinstance(base['variants'], list):
            raise ValueError('The print area or variant table is missing.')
        if any(not isinstance(a, list) or len(a) < 6 for a in base['areas']):
            raise ValueError('The print area is not in Teeinblue format.')
        for variant in base['variants']:
            if not isinstance(variant, list) or len(variant) < 4:
                raise ValueError('The variant is not in Teeinblue format.')
            vid = str(variant[0])
            if not re.fullmatch(r'[0-9]{1,15}', vid) or vid in routes:
                raise ValueError('Duplicate or invalid Teeinblue variant ID.')
            # Bind the reusable approval to the complete source specification.
            spec = [base_id, provider, base['name'], base['code'], variant, base['areas']]
            signature = hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()
            routes[vid] = dict(base=base_id, provider=provider, catalog=str(base['code']),
                               fulfilled=str(variant[1]), spec=signature, name=base['name'],
                               variant=variant, print_areas=base['areas'],
                               areas=[str(a[1]).lower().removeprefix('artwork_') for a in base['areas']])
    if not routes:
        raise ValueError('The catalog contains no variants.')
    return routes


def get_routes(db):
    if CATALOG not in db.info:
        state = db.get(State, CATALOG)
        db.info[CATALOG] = json.loads(state.value) if state else {}
    return db.info[CATALOG]


def source_for(routes, sku):
    parsed = parse_shopify_campaign_sku(sku)
    route = routes.get(parsed['tib_variant_id']) if parsed else None
    return scoped_route(route)


def scoped_route(route):
    if route and route.get('provider') == 'dreamship' and route.get('variant_areas'):
        keys = route['variant_areas']
        return dict(route, areas=keys, print_areas=[a for a in route['print_areas']
                    if str(a[1]).lower().removeprefix('artwork_') in keys])
    return route


def observed_providers(order):
    observation = order.teeinblue_fulfillment
    result = {}
    for line in json.loads(observation.lines_json or '{}').values() if observation else ():
        key, provider = line.get('item_id'), (line.get('provider') or '').lower()
        if key and provider:
            result.setdefault(key, set()).add(provider)
    return {key: next(iter(names)) if len(names) == 1 else 'conflict' for key, names in result.items()}


def approval_fields(row):
    return dict(provider=row.provider, product_id=row.teeinblue_product_base_id,
                catalog_id=row.fulfillment_catalog_id, variant_id=row.provider_variant_id,
                printarea_key=json.loads(row.printarea_keys_json)[0], maker_location=row.maker_location,
                product_location=row.product_location)


def variant_profile(row):
    return [row.provider, row.teeinblue_product_base_id, row.teeinblue_variant_id,
            row.fulfillment_catalog_id, row.provider_variant_id, row.fulfilled_sku,
            json.loads(row.printarea_keys_json), row.maker_location, row.product_location]


def matches_source(row, route):
    return (row.provider in SUPPORTED and row.provider == route['provider']
            and row.teeinblue_product_base_id == route['base']
            and row.fulfillment_catalog_id == route['catalog']
            and (row.fulfilled_sku if row.provider == 'merchize' else row.provider_variant_id) == route['fulfilled'] and bool(route['fulfilled'])
            and bool(route['areas']) and json.loads(row.printarea_keys_json) == route['areas']
            and (row.provider != 'printway' or bool(row.fulfilled_sku and row.maker_location)))


def store_directory(db, routes, *, partial=False):
    state = db.get(State, CATALOG, with_for_update=True)
    old = json.loads(state.value) if state else {}
    for vid, route in routes.items():
        previous = old.get(vid, {})
        if previous.get('spec') == route['spec'] and previous.get('variant_areas'):
            route['variant_areas'] = previous['variant_areas']
    approved = {}
    for row in db.scalars(select(DirectSku).where(DirectSku.confirmed.is_(True))):
        route = routes.get(row.teeinblue_variant_id)
        if route and matches_source(row, scoped_route(route)):
            approved.setdefault(row.teeinblue_variant_id, set()).add(json.dumps(variant_profile(row)))
    for vid, route in routes.items():
        profiles = approved.get(vid, set())
        previous = old.get(vid, {})
        if previous and (previous.get('spec') != route['spec'] or previous.get('changed')):
            route['changed'] = True
        elif len(profiles) == 1:
            route['profile'] = json.loads(next(iter(profiles)))
    for vid in old.keys() - routes.keys():
        routes[vid] = old[vid] if partial else dict(old[vid], changed=True)
    if not state:
        state = State(key=CATALOG)
        db.add(state)
    state.value = json.dumps(routes)
    db.info[CATALOG] = routes


def confirmed_for(db, sku, route):
    row = db.get(DirectSku, sku)
    if row and row.confirmed:
        return row if matches_source(row, route) else None
    profile = route.get('profile')
    if not profile or (row and variant_profile(row) != profile):
        return None
    # A designation in the source catalog alone cannot authorize a new mapping.
    candidates = db.scalars(select(DirectSku).where(
        DirectSku.confirmed.is_(True), DirectSku.teeinblue_variant_id == profile[2])).all()
    if not candidates or any(variant_profile(r) != profile for r in candidates):
        return None
    template = candidates[0]
    values = approval_fields(template)
    existing = db.get(Mapping, sku)
    if existing and any(getattr(existing, k) != v for k, v in values.items()):
        return None
    try:
        with db.begin_nested():
            if row is None:
                row = DirectSku(shopify_sku=sku)
                for k in ('provider', 'teeinblue_product_base_id', 'teeinblue_variant_id', 'fulfilled_sku',
                          'fulfillment_catalog_id', 'provider_variant_id', 'printarea_keys_json',
                          'maker_location', 'product_location'):
                    setattr(row, k, getattr(template, k))
                db.add(row)
            row.confirmed = True
            if not existing:
                db.add(Mapping(sku=sku, **values))
            db.add(Activity(actor='teeinblue', event='reuse_mapping',
                            detail=f'{sku} · Product Base {route["base"]} · TIB Variant {profile[2]} · {template.shopify_sku}'))
        return row
    except IntegrityError:
        saved = db.get(DirectSku, sku, populate_existing=True)
        return saved if saved and saved.confirmed and variant_profile(saved) == profile else None


def assign_source(db, item, route, observed='', protected=False):
    source = observed or (route or {}).get('provider', '')
    if not source:
        return 'missing'
    if source not in SUPPORTED and source != 'conflict':
        source = catalog_names(db).get(source.lower(), source)
    item.provider_hint = source
    if source == 'conflict' or (route and (source != route['provider'] or route.get('changed'))):
        return 'conflict'
    if source == 'printify' and route and not protected and not item.reviewed and not item.review_signature:
        saved = db.get(DirectSku, item.sku)
        rule = db.get(Mapping, item.sku)
        if (saved and saved.confirmed and saved.provider == source and rule and rule.provider == source
                and saved.teeinblue_product_base_id == route['base'] and saved.fulfillment_catalog_id == route['catalog']
                and saved.provider_variant_id == rule.variant_id == route['fulfilled'] and rule.blueprint_id == route['catalog']
                and rule.print_provider_id.isdigit() and item.provider in ('', source)
                and json.loads(saved.printarea_keys_json) == route['areas']):
            fields = {**approval_fields(saved), 'blueprint_id':rule.blueprint_id, 'print_provider_id':rule.print_provider_id}
            if any(getattr(item,k) and getattr(item,k) != v for k,v in fields.items()
                   if k != 'printarea_key' or item.variant_id or item.printarea_key != 'front'):
                return 'conflict'
            for k,v in fields.items():
                setattr(item,k,v)
            return 'mapped'
    if source not in SUPPORTED:
        return 'legacy'
    if item.provider and item.provider != source:
        return 'conflict'
    if protected or item.reviewed or item.review_signature:
        return 'source_only'
    if not item.provider:
        item.provider = source
    if not route:
        return 'source_only'
    row = confirmed_for(db, item.sku, scoped_route(route))
    if not row:
        return 'source_only'
    fields = approval_fields(row)
    if any(getattr(item, k) and getattr(item, k) != v for k, v in fields.items()
           if k != 'printarea_key' or item.variant_id or item.printarea_key != 'front'):
        return 'conflict'
    for key, value in fields.items():
        setattr(item, key, value)
    return 'mapped'


def reconcile_orders(db, user):
    routes = get_routes(db)
    counts = Counter()
    sources = Counter()
    orders = db.scalars(select(Order).order_by(Order.id).options(selectinload(Order.items),
                        selectinload(Order.jobs)).with_for_update()).all()
    for order in orders:
        observed = observed_providers(order)
        protected = bool(order.jobs) or bool(order.teeinblue_fulfillment and order.teeinblue_fulfillment.blocks_dispatch)
        for item in order.items:
            route = source_for(routes, item.sku)
            result = assign_source(db, item, route, observed.get(item.id, ''), protected)
            counts[result] += 1
            if result != 'missing':
                sources[item.provider_hint] += 1
    report = dict(orders=len(orders), lines=sum(counts.values()), sources=dict(sources),
                  results=dict(counts), bases=len({v['base'] for v in routes.values()}), variants=len(routes))
    record = db.get(State, REPORT)
    if not record:
        record = State(key=REPORT)
        db.add(record)
    record.value = json.dumps(report)
    db.add(Activity(actor=user.email, event='reconcile_source_providers', detail=record.value))
    return report
