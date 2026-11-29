"""Authenticated catalog mapping for the selected Printify shop."""
import json
import re

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .config import settings
from .models import Activity, DirectSku, Item, Mapping, Order, State
from .providers import ProviderError, artwork_area
from .source_routing import CATALOG, approval_fields, get_routes, observed_providers, source_for, variant_profile
from .teeinblue_crosswalk import parse_shopify_campaign_sku


def dispatch_setup():
    """Inspect the configured PAT for UI readiness. Printify authorizes every request."""
    import base64
    import time
    if not settings.printify_shop_id.isdigit() or not settings.printify_token:
        return 'Configure the Printify shop ID and API token.'
    try:
        _, payload, _ = settings.printify_token.split('.')
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        scopes = claims['scopes']
        if type(scopes) is not list or not all(isinstance(s, str) for s in scopes):
            raise ValueError
        if float(claims['exp']) <= time.time():
            return 'The Printify API token has expired.'
    except (ValueError, TypeError, KeyError, AttributeError):
        return 'Configure a Printify personal access token with orders.read and orders.write.'
    missing = sorted({'orders.read', 'orders.write'} - set(scopes))
    return 'Printify API token needs ' + ', '.join(missing) + '.' if missing else ''


def read(path, *, params=None, client=None):
    if not settings.printify_token or not settings.printify_shop_id.isdigit():
        raise ProviderError('Configure the Printify shop ID and API token.')
    url = 'https://api.printify.com/v1/' + path
    headers = {'Authorization':'Bearer ' + settings.printify_token, 'User-Agent':'WarmistryOperations'}
    try:
        response = (client.get if client else httpx.get)(url, headers=headers, params=params,
                                                         timeout=15, follow_redirects=False)
        if response.status_code != 200:
            raise ProviderError(f'Printify returned HTTP {response.status_code}. Check the API token and its scopes.')
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ProviderError('The Printify response could not be verified.') from exc


def shop_path(resource):
    if not settings.printify_shop_id.isdigit():
        raise ProviderError('Configure the numeric Printify shop ID.')
    return 'shops/' + settings.printify_shop_id + '/' + resource


def check_connection():
    shops = read('shops.json')
    if not isinstance(shops, list) or not any(str(s.get('id')) == settings.printify_shop_id for s in shops):
        raise ProviderError('The configured shop is unavailable to this Printify token.')
    products = read(shop_path('products.json'), params={'limit':1})
    if not isinstance(products, dict) or not isinstance(products.get('data'), list):
        raise ProviderError('Printify did not return the shop catalog.')
    try:
        orders = read(shop_path('orders.json'), params={'limit':1})
    except ProviderError as error:
        return 'Printify shop and product catalog verified. Order lookup unavailable. ' + str(error)
    if not isinstance(orders, dict) or not isinstance(orders.get('data'), list):
        raise ProviderError('Printify order lookup returned an unknown response.')
    return 'Printify shop, catalog and order lookup verified.'


def mapped_item(db, item, direct):
    if not direct or not direct.confirmed or direct.provider != 'printify' or item.provider != 'printify':
        return False
    route = source_for(get_routes(db), item.sku)
    rule = db.get(Mapping, item.sku)
    return bool(route and rule and rule.provider == 'printify' and route['provider'] == 'printify'
                and not route.get('changed') and item.provider_hint in ('', 'printify')
                and observed_providers(item.order).get(item.id, 'printify') == 'printify'
                and item.product_id == direct.teeinblue_product_base_id == route['base']
                and item.catalog_id == item.blueprint_id == rule.blueprint_id == direct.fulfillment_catalog_id == route['catalog']
                and item.variant_id == direct.provider_variant_id == rule.variant_id == route['fulfilled']
                and item.print_provider_id.isdigit() and item.print_provider_id == rule.print_provider_id
                and json.loads(direct.printarea_keys_json) == route['areas'])


def dimensions(areas):
    return {artwork_area(a[1]): (int(a[3]), int(a[4])) for a in areas}


def verify_variant(route, product_id):
    if not re.fullmatch('[a-zA-Z0-9_-]{1,80}', product_id):
        raise ValueError('Select a product from the Printify shop.')
    p = read(shop_path('products/' + product_id + '.json'))
    if (not isinstance(p, dict) or str(p.get('id')) != product_id or
            str(p.get('blueprint_id')) != route['catalog']):
        raise ValueError('The shop product and the Teeinblue blueprint differ.')
    printer = str(p.get('print_provider_id', ''))
    variant = route['fulfilled']
    if not all(re.fullmatch('[0-9]+', n) for n in (printer, variant, route['catalog'])):
        raise ValueError('Printify catalog identifiers must be numeric.')
    enabled = [v for v in p.get('variants', []) if str(v.get('id')) == variant and v.get('is_enabled') is True]
    if len(enabled) != 1:
        raise ValueError('The original variant is not enabled on this Printify shop product.')
    data = read(f"catalog/blueprints/{route['catalog']}/print_providers/{printer}/variants.json")
    variants = [v for v in data.get('variants', []) if str(v.get('id')) == variant] if isinstance(data, dict) else []
    if len(variants) != 1:
        raise ValueError('The exact variant is missing from this print provider’s catalog.')
    spec = dimensions(route['print_areas'])
    if len(spec) != len(route['print_areas']):
        raise ValueError('Duplicate print positions in the Product Base.')
    slots = variants[0].get('placeholders', [])
    if not spec or len(slots) != len(spec) or {s['position']:(int(s['width']),int(s['height'])) for s in slots} != spec:
        raise ValueError('The Printify variant print positions or dimensions differ from Teeinblue.')
    groups = [g for g in p.get('print_areas', []) if variant in {str(x) for x in g.get('variant_ids', [])}]
    if len(groups) != 1 or {s['position'] for s in groups[0].get('placeholders', [])} != set(spec):
        raise ValueError('The selected shop product does not cover the required print areas.')
    return printer


def save_verified(db, sku, route, actor, *, fulfilled='', maker='', location='', printer='', verified_areas=None,
                  user_id=None):
    """Store supplier evidence and apply only to editable lines with the same source."""
    parsed = parse_shopify_campaign_sku(sku)
    if not parsed:
        raise ValueError('Enter a complete Teeinblue campaign SKU.')
    vid = parsed['tib_variant_id']
    state = db.get(State, CATALOG, with_for_update=True, populate_existing=True)
    routes = json.loads(state.value) if state else {}
    current = routes.get(vid)
    if not current or current.get('changed') or current['spec'] != route['spec']:
        raise ValueError('The original Product Base has changed. Recheck the variant.')
    provider = current['provider']
    keys = verified_areas if verified_areas is not None else current['areas']
    if not keys or not set(keys) <= set(current['areas']):
        raise ValueError('The selected print areas differ from the source.')
    if verified_areas is not None and keys != current['areas']:
        if provider != 'dreamship' or (current.get('variant_areas') and keys != current['variant_areas']):
            raise ValueError('Conflicting variant-specific print areas.')
        current['variant_areas'] = keys
    direct = DirectSku(shopify_sku=sku, provider=provider, teeinblue_product_base_id=current['base'],
        teeinblue_variant_id=vid, provider_variant_id=current['fulfilled'], fulfillment_catalog_id=current['catalog'],
        fulfilled_sku=fulfilled, printarea_keys_json=json.dumps(keys), maker_location=maker, product_location=location,
        confirmed=True, confirmed_by=user_id)
    fields = approval_fields(direct)
    if provider == 'printify':
        if not printer.isdigit():
            raise ValueError('A verified Printify print provider is required.')
        fields.update(blueprint_id=current['catalog'], print_provider_id=printer)
    elif provider not in ('dreamship','printway'):
        raise ValueError('Unsupported catalog provider.')
    existing = db.get(DirectSku, sku, with_for_update=True)
    rule = db.get(Mapping, sku, with_for_update=True)
    if existing and variant_profile(existing) != variant_profile(direct):
        raise ValueError('A different direct mapping already exists for this SKU.')
    if rule and any(getattr(rule,k) != val for k,val in fields.items()):
        raise ValueError('An existing SKU rule differs from the verified catalog.')
    if not existing:
        db.add(direct)
    else:
        existing.confirmed = True
        if user_id:
            existing.confirmed_by = user_id
    if not rule:
        db.add(Mapping(sku=sku, **fields))
    if current.get('profile') and current['profile'] != variant_profile(direct):
        raise ValueError('A different variant approval exists in the source directory.')
    if provider != 'printify':
        current['profile'] = variant_profile(direct)
    state.value = json.dumps(routes)
    db.info[CATALOG] = routes
    touched = []
    order_ids = select(Item.order_id).where(Item.sku == sku)
    for order in db.scalars(select(Order).where(Order.id.in_(order_ids)).order_by(Order.id).with_for_update()):
        if (order.cancelled or order.jobs or order.fulfillment not in ('', 'UNFULFILLED') or
                order.teeinblue_fulfillment and order.teeinblue_fulfillment.blocks_dispatch):
            continue
        observed = observed_providers(order)
        for item in order.items:
            if (item.sku != sku or not item.remaining or item.reviewed or item.review_signature
                    or any(p and p != provider for p in (item.provider,item.provider_hint,observed.get(item.id)))):
                continue
            if any(getattr(item,k) and getattr(item,k) != val for k,val in fields.items()
                   if k != 'printarea_key' or item.variant_id or item.printarea_key != 'front'):
                continue
            for k,val in fields.items():
                setattr(item,k,val)
            touched.append((order.name,item.id))
    db.add(Activity(actor=actor, event='mapping_approved', detail=f'{sku} · {provider} · {current["fulfilled"]} · {len(touched)} open lines'))
    return touched


def install(app, permit, guard, render, redirect, get_db):
    # FastAPI resolves these annotations when registering its routes.
    from fastapi import Depends, Form, Request
    from sqlalchemy.orm import Session
    from .models import User

    @app.get('/mappings/printify/catalog')
    def catalog(request:Request, page:int=1, u:User=Depends(permit('mapping'))):
        page = max(1, min(page, 10000))
        rows, last, error = [], page, ''
        try:
            data = read(shop_path('products.json'), params={'page':page, 'limit':25})
            rows = [{'id':p['id'],'name':p['title'],'blueprint':p['blueprint_id'],'printer':p['print_provider_id']}
                    for p in data['data']]
            last = int(data.get('last_page',page))
        except (ProviderError, TypeError, KeyError, ValueError, AttributeError) as exc:
            error = str(exc) if isinstance(exc, ProviderError) else 'Unexpected Printify catalog response.'
        return render(request,'printify_catalog.html',dict(rows=rows,page=page,last=last,error=error),u)

    @app.post('/integrations/check-printify')
    def check(request:Request, csrf:str=Form(''), u:User=Depends(permit('api_admin'))):
        guard(request,csrf)
        try:
            message = check_connection()
        except ProviderError as exc:
            message = str(exc)
        return redirect('/integrations',message)

    @app.post('/mappings/printify/map')
    def approve(request:Request, sku:str=Form(...), product_id:str=Form(...), verified:str=Form(''),
                csrf:str=Form(''), u:User=Depends(permit('mapping')), db:Session=Depends(get_db)):
        guard(request,csrf)
        sku = sku.strip()
        try:
            route = source_for(get_routes(db), sku)
            if verified != 'yes' or not route or route['provider'] != 'printify' or route.get('changed'):
                raise ValueError('Verify the original Printify Product Base and catalog variant.')
            printer = verify_variant(route, product_id.strip())
            rows = save_verified(db, sku, route, str(u.id), user_id=u.id, printer=printer)
            db.commit()
            message = f'Approved Printify SKU {sku} and matched {len(rows)} open order lines.'
        except (ProviderError, ValueError, KeyError, TypeError, IntegrityError) as exc:
            db.rollback()
            message = str(exc) if isinstance(exc,(ValueError,ProviderError)) else 'The catalog or mapping changed. Recheck the variant.'
        return redirect('/mappings?view=mappings&provider=printify', message)
