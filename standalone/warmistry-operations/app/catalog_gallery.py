"""Visual product selection for all provider mapping workflows."""
import json
import re
from threading import Lock
from time import monotonic
from urllib.parse import urlencode

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import printify_catalog
from .assisted_mapping import printway_detail, MatchingError
from .catalog_display import presentation
from .catalog_sources import merchize_reference, merchize_storefront, printway_collections
from .merchize import Merchize
from .models import CatalogProvider, Item, Order, User
from .source_routing import get_routes, source_for
from .provider_catalog_browser import CatalogError, browse, dreamship_categories
from .provider_workspace import NATIVE, variant_key
from .providers import ProviderError

SIZE = 50
_blueprints = {}
_blueprints_at = 0
_blueprint_lock = Lock()


def blueprint_directory():
    global _blueprints_at, _blueprints
    with _blueprint_lock:
        if monotonic() - _blueprints_at < 1800 and _blueprints:
            return _blueprints
        data = printify_catalog.read('catalog/blueprints.json')
        if not isinstance(data, list):
            raise ProviderError('Printify did not return the blueprint catalog.')
        _blueprints = {str(b['id']): {'name':b['title'], **presentation(b, b['title'])}
                       for b in data if isinstance(b, dict) and b.get('id') and isinstance(b.get('title'), str)}
        _blueprints_at = monotonic()
        return _blueprints


def printify_page(page, route=None):
    data = printify_catalog.read(printify_catalog.shop_path('products.json'), params={'page':page, 'limit':SIZE})
    if not isinstance(data, dict) or not isinstance(data.get('data'), list):
        raise ProviderError('Printify did not return the shop products.')
    directory = blueprint_directory() if data['data'] else {}
    cards = {}
    for p in data['data']:
        if not isinstance(p, dict) or not p.get('id'):
            continue
        blueprint, printer = str(p.get('blueprint_id', '')), str(p.get('print_provider_id', ''))
        if not blueprint.isdigit() or not printer.isdigit():
            continue
        if route and route['catalog'] != blueprint:
            continue
        key = blueprint + '-' + printer
        meta = directory.get(blueprint) or {'name':'Blueprint ' + blueprint, **presentation({}, '')}
        card = cards.setdefault(key, dict(meta, key=key, printer=printer, code='Blueprint ' + blueprint + ' · Print provider ' + printer, variants={}))
        areas = {}
        for group in p.get('print_areas') or []:
            positions = tuple(sorted(s['position'] for s in group.get('placeholders', []) if s.get('position')))
            for vid in group.get('variant_ids', []):
                areas[str(vid)] = positions
        for v in p.get('variants') or []:
            vid = str(v.get('id', ''))
            if v.get('is_enabled') is not True or not vid.isdigit() or not areas.get(vid):
                continue
            if route and (route['fulfilled'] != vid or set(route['areas']) != set(areas[vid])):
                continue
            sides = ', '.join(areas[vid])
            choice = vid + ':' + sides
            card['variants'].setdefault(choice, dict(key=choice, id=vid, name=v.get('title') or vid,
                                                     sides=sides, ref=p['id']))
    for c in cards.values():
        c['variants'] = list(c['variants'].values())
    return [c for c in cards.values() if c['variants'] or not route], page < int(data.get('last_page') or page)


def merchize_page(page, search, route=None, sku=''):
    page_size = 16
    params = {'page':page, 'limit':page_size}
    if search:
        params['search'] = search[:120]
    data = Merchize().read('GET', '/product/catalog', params=params)
    if not isinstance(data, dict) or not isinstance(data.get('products'), list):
        raise ProviderError('Merchize did not return the catalog.')
    cards = []
    public = merchize_reference()
    fresh = None
    for p in data['products']:
        if not isinstance(p, dict) or not p.get('sku'):
            continue
        code = str(p['sku'])
        if route and code != route['catalog']:
            continue
        name = p.get('name') or p.get('title') or code
        vs = [dict(key=v['sku'], id=v['sku'], name=v.get('title') or v.get('name') or v['sku'],
                   href='/mappings/new?' + urlencode(dict(provider='merchize',code=code,fulfilled=v['sku'],sku=sku)))
              for v in p.get('variants') or [] if isinstance(v, dict) and v.get('sku') and (not route or route['fulfilled']==v['sku'])]
        visual = presentation(p, name)
        if not visual['image'] or not visual['categories']:
            info = public.get(code)
            if not info:
                if fresh is None:
                    fresh = merchize_storefront()
                info = fresh.get(code)
            if info:
                visual['image'] = visual['image'] or info['image']
                visual['categories'] = visual['categories'] or info['categories']
                visual['supplier_url'] = info['link']
                if visual['categories']:
                    visual['group'] = ''
        cards.append(dict(key=code, code=code, name=name, variants=vs, **visual))
    total = data.get('total') or data.get('total_count')
    more = page*page_size < int(total) if str(total).isdigit() else len(data['products']) >= page_size
    return cards, more


def imported_page(provider, page):
    rows = json.loads(provider.catalog)
    cards = {}
    for r in rows[(page-1)*SIZE:page*SIZE]:
        key = r['product_id']
        card = cards.setdefault(key, dict(key=key, code=key, name=r['product_name'], variants=[],
                                         **presentation(r,r['product_name'])))
        card['variants'].append(dict(key=r['variant_id'], id=r['variant_id'], name=r['sku'],
                                     sides=', '.join(r['print_areas']),
                                     href='/mappings/new?' + urlencode(dict(provider=provider.key, variant=variant_key(r)))))
    return list(cards.values()), page*SIZE < len(rows)


def install(app, permit, render, get_db):
    @app.get('/mappings/gallery/{provider}')
    def gallery(provider: str, request: Request, page: int = 1, collection: str = '', q: str = '',
                sku: str = '', part: bool = False, u: User = Depends(permit('mapping')), db: Session = Depends(get_db)):
        custom = None if provider in NATIVE else db.get(CatalogProvider, provider)
        if provider not in NATIVE and not custom:
            raise HTTPException(404, detail='Provider not found.')
        if not 1 <= page <= 1000 or (collection and (provider != 'dreamship' or not re.fullmatch('[0-9]{1,18}',collection))):
            raise HTTPException(400, detail='Invalid catalog page or collection.')
        routes = get_routes(db) if provider in NATIVE else {}
        route = source_for(routes, sku) if sku else None
        if sku and (not route or route.get('changed') or route['provider'] != provider):
            raise HTTPException(400, detail='This SKU has no verified source for the selected provider.')
        cards, collections, more, error, category_error = [], [], False, '', ''
        if provider == 'dreamship' and not part and not route:
            try:
                collections = dreamship_categories()
            except CatalogError:
                category_error = 'Dreamship categories are unavailable. You can still browse products.'
        try:
            if provider == 'printify':
                cards, more = printify_page(page, route)
            elif provider == 'merchize':
                cards, more = merchize_page(page, route['catalog'] if route else q, route, sku)
            elif custom:
                cards, more = imported_page(custom,page)
            else:
                if route and provider=='printway':
                    catalog = {'items':[printway_detail(route['catalog'])], 'has_next':False}
                elif route:
                    catalog = browse(provider, item_id=route['catalog'])
                else:
                    catalog = browse(provider, page=page, limit=24, category=collection)
                collections_by_id = {}
                if provider=='printway' and any(not row['categories'] for row in catalog['items']):
                    collections_by_id = printway_collections()
                for row in catalog['items']:
                    if not row['categories'] and row['id'] in collections_by_id:
                        row = dict(row, categories=collections_by_id[row['id']], group='')
                    code = row['code'] if provider == 'printway' else row['id']
                    if code:
                        query = dict(provider=provider,code=code)
                        if route:
                            query.update(base_id=route['base'], sku=sku, tib_variant_id=route['variant'][0])
                        cards.append(dict(row, key=code, code=code, name=row['name'] or code,
                                          href='/mappings/assistant?' + urlencode(query),
                                          search=' '.join(' '.join(v[k] for k in ('id','sku','name','size','color')) for v in row['variants']),
                                          variants=[]))
                more = catalog['has_next']
        except (ProviderError, CatalogError, MatchingError, ValueError, KeyError, TypeError) as exc:
            error = str(exc) if isinstance(exc,(ProviderError,CatalogError,MatchingError)) else 'The supplier catalog response could not be read.'
        args = dict(provider=provider, name=NATIVE.get(provider) or custom.name, cards=cards,
                    page=page, collections=collections, collection=collection, error=error, category_error=category_error,
                    q=q[:120], sku=sku, next_url='', previous_url='', suggestions=[])
        params = {k:v for k,v in dict(collection=collection,q=q[:120],sku=sku).items() if v}
        if more and page<1000:
            args['next_url'] = '?' + urlencode(dict(params,page=page+1))
        if page>1:
            args['previous_url'] = '?' + urlencode(dict(params,page=page-1))
        if not part and routes:
            order_skus = db.scalars(select(Item.sku).join(Item.order).where(Item.remaining>0, Item.sku!='',
                                    Order.cancelled.is_(False), Order.fulfillment!='FULFILLED').distinct().order_by(Item.sku))
            for candidate in order_skus:
                source = source_for(routes, candidate)
                if source and source['provider']==provider and not source.get('changed'):
                    args['suggestions'].append((candidate,source['name'],source['variant'][2:]))
        return render(request,'catalog_cards.html' if part else 'catalog_gallery.html',args,u,
                      status_code=502 if part and error else 200)
