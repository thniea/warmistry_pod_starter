"""Provider directory, catalog connections and staff-approved catalog SKU rules."""
from collections import Counter
import hashlib
import json
import re
import unicodedata
from urllib.parse import urlencode

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import provider_feeds as feeds
from .config import settings
from .models import Activity, CatalogProvider, DirectSku, Item, Mapping, User, utcnow
from .source_routing import get_routes, observed_providers, source_for
from .teeinblue_crosswalk import parse_shopify_campaign_sku

NATIVE = {'printway': 'Printway', 'dreamship': 'Dreamship', 'merchize': 'Merchize', 'printify':'Printify'}


def directory_cards(db, direct):
    configured = {'printway': settings.printway_token, 'dreamship': settings.dreamship_token,
                  'merchize': settings.merchize_base and settings.merchize_token,
                  'printify':settings.printify_token and settings.printify_shop_id}
    counts = Counter(d.provider for d in direct if d.confirmed)
    cards = [dict(key=k, name=name, native=True, status='API configured' if configured[k] else 'Setup required',
                  configured=bool(configured[k]), count=counts[k]) for k, name in NATIVE.items()]
    for p in db.scalars(select(CatalogProvider).order_by(CatalogProvider.name)):
        cards.append(dict(key=p.key, name=p.name, native=False, configured=True, count=counts[p.key],
                          status='Feed connected' if p.mode == 'feed' else 'File imported'))
    return cards


def provider_key(name):
    plain = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().lower()
    key = re.sub('[^a-z0-9]+', '-', plain).strip('-')[:30].rstrip('-')
    if not key:
        key = 'provider-' + hashlib.sha256(name.encode()).hexdigest()[:12]
    if key in NATIVE or key in ('printify', 'unknown', 'unassigned', 'conflict'):
        raise ValueError('This provider already exists or its name is reserved.')
    return key


def variant_key(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def replace_catalog(db, provider, rows):
    # A refresh must not silently change an already approved SKU or its print specification.
    available = {(v['product_id'], v['variant_id']): v for v in rows}
    for rule in db.scalars(select(DirectSku).where(DirectSku.provider == provider.key, DirectSku.confirmed.is_(True))):
        match = available.get((rule.fulfillment_catalog_id, rule.provider_variant_id))
        if not match or match['sku'] != rule.fulfilled_sku or match['print_areas'] != json.loads(rule.printarea_keys_json):
            raise ValueError(f'The new catalog changes the approved variant for {rule.shopify_sku}. The previous catalog was kept.')
    provider.catalog = json.dumps(rows, ensure_ascii=False)
    provider.updated_at = utcnow()


def approve_catalog_rule(db, p, row, sku, user):
    if not sku or len(sku) > 250 or any(ord(c) < 32 for c in sku):
        raise ValueError('Enter a valid Shopify SKU.')
    route = source_for(get_routes(db), sku)
    if route and (route['provider'] != p.key or route.get('changed') or set(route['areas']) != set(row['print_areas'])):
        raise ValueError('The Teeinblue provider or print areas differ from this selection. Reconcile the source first.')
    direct = db.get(DirectSku, sku, with_for_update=True)
    rule = db.get(Mapping, sku, with_for_update=True)
    if any(r and r.provider != p.key for r in (direct, rule)):
        raise ValueError('This Shopify SKU already has a mapping to another provider.')
    previous = rule.variant_id if rule else ''
    if not direct:
        direct = DirectSku(shopify_sku=sku, provider=p.key)
        db.add(direct)
    if not rule:
        rule = Mapping(sku=sku, provider=p.key)
        db.add(rule)
    direct.teeinblue_variant_id = (parse_shopify_campaign_sku(sku) or {}).get('tib_variant_id', '')
    direct.teeinblue_product_base_id = rule.product_id = (route or {}).get('base', '')
    direct.fulfillment_catalog_id = rule.catalog_id = row['product_id']
    direct.provider_variant_id = rule.variant_id = row['variant_id']
    direct.fulfilled_sku = row['sku']
    direct.printarea_keys_json = json.dumps(row['print_areas'])
    rule.printarea_key = row['print_areas'][0]
    direct.confirmed, direct.confirmed_by = True, user.id
    for item in db.scalars(select(Item).where(Item.sku == sku).with_for_update()):
        order = item.order
        source = observed_providers(order).get(item.id) or item.provider_hint
        if (item.reviewed or item.review_signature or order.jobs or order.cancelled or
                order.fulfillment == 'FULFILLED' or (order.teeinblue_fulfillment and order.teeinblue_fulfillment.blocks_dispatch)
                or (source and source.strip().lower() not in (p.key, p.name.lower())) or item.provider not in ('', p.key)
                or item.variant_id not in ('', previous, row['variant_id'])):
            continue
        for field in ('provider', 'product_id', 'catalog_id', 'variant_id', 'printarea_key'):
            setattr(item, field, getattr(rule, field))
    db.add(Activity(actor=str(user.id), event='mapping_approved', detail=f'{p.name} · {sku} · {row["variant_id"]}'))


def install(app, permit, guard, render, redirect, get_db):
    admin, operator = permit('api_admin'), permit('mapping')

    def custom(db, key, lock=False):
        p = db.get(CatalogProvider, key, with_for_update=lock)
        if not p:
            raise HTTPException(404, detail='Provider not found.')
        return p

    @app.get('/mappings/providers/new')
    def new_provider(request: Request, mode: str = 'feed', provider: str = '', u: User = Depends(admin),
                     db: Session = Depends(get_db)):
        p = custom(db, provider) if provider else None
        fields, auth = feeds.feed_schema(), 'none'
        if p and p.mode == 'feed' and mode == 'feed':
            try:
                _, auth, _, fields = feeds.unseal(p.connection)
            except ValueError:
                pass  # A rotated encryption secret can be repaired by entering a fresh connection.
        return render(request, 'provider_connect.html', {'p': p, 'mode': mode if mode in ('feed','file') else 'feed',
                      'schema': fields, 'auth': auth}, u)

    @app.get('/mappings/providers/template.csv')
    def template(u: User = Depends(operator)):
        return Response(feeds.SAMPLE, media_type='text/csv', headers={'Content-Disposition': 'attachment; filename=provider-catalog.csv'})

    @app.post('/mappings/providers/connect')
    def connect(request: Request, name: str = Form(''), provider: str = Form(''), mode: str = Form(...),
                url: str = Form(''), auth: str = Form('none'), token: str = Form(''),
                catalog: UploadFile | None = File(None), list_path: str = Form(''),
                product_field: str = Form('product_id'), name_field: str = Form('product_name'),
                variant_field: str = Form('variant_id'), sku_field: str = Form('sku'),
                areas_field: str = Form('print_areas'), csrf: str = Form(''), u: User = Depends(admin),
                db: Session = Depends(get_db)):
        guard(request, csrf)
        p = custom(db, provider, True) if provider else None
        name = p.name if p else name.strip()
        try:
            if not 1 <= len(name) <= 100:
                raise ValueError('Enter a provider name of up to 100 characters.')
            key = p.key if p else provider_key(name)
            if not p and db.get(CatalogProvider, key):
                raise ValueError('A provider with that name is already registered.')
            schema = feeds.feed_schema(list_path.strip(), [v.strip() for v in (
                product_field, name_field, variant_field, sku_field, areas_field)])
            if mode == 'file' and catalog:
                rows = feeds.parse_catalog(catalog.file.read(feeds.LIMIT + 1), schema)
                connection = ''
            elif mode == 'feed':
                url = url.strip()
                if not url and p and p.mode == 'feed':
                    url, old_auth, old_key, _ = feeds.unseal(p.connection)
                    if auth == old_auth and auth != 'none' and not token:
                        token = old_key
                rows = feeds.fetch_catalog(url.strip(), auth, token, schema)
                connection = feeds.seal([url.strip(), auth, token, schema])
            else:
                raise ValueError('Choose a catalog file to import.')
            if not p:
                p = CatalogProvider(key=key, name=name)
            p.mode, p.connection = mode, connection
            replace_catalog(db, p, rows)
            db.add(p)
            db.add(Activity(actor=str(u.id), event='provider_connected', detail=name))
            db.commit()
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            error = str(exc) if isinstance(exc, ValueError) else 'The provider changed. Reload and try again.'
            return render(request, 'provider_connect.html', {'p': custom(db, provider) if provider else None,
                          'mode': mode, 'name': name, 'error': error, 'auth':auth,
                          'schema':{'list':list_path,'fields':dict(zip(feeds.COLUMNS,(product_field,name_field,variant_field,sku_field,areas_field)))}}, u, status_code=400)
        return redirect('/mappings/providers/' + key, f'{name} catalog saved · {len(rows)} variants.')

    @app.post('/mappings/providers/{key}/refresh')
    def refresh(key: str, request: Request, csrf: str = Form(''), u: User = Depends(admin), db: Session = Depends(get_db)):
        guard(request, csrf)
        p = custom(db, key, True)
        try:
            if p.mode != 'feed':
                raise ValueError('Upload a new file to update this catalog.')
            rows = feeds.fetch_catalog(*feeds.unseal(p.connection))
            replace_catalog(db, p, rows)
            db.add(Activity(actor=str(u.id), event='provider_catalog_refresh', detail=p.name))
            db.commit()
            message = f'Updated {len(rows)} catalog variants.'
        except ValueError as exc:
            db.rollback()
            message = str(exc)
        return redirect('/mappings/providers/' + key, message)

    @app.get('/mappings/providers/{key}')
    def catalog_page(key: str, request: Request, q: str = '', page: int = 1, u: User = Depends(operator), db: Session = Depends(get_db)):
        p = custom(db, key)
        rows = [r for r in json.loads(p.catalog) if q.casefold().strip() in ' '.join(r[k] for k in feeds.COLUMNS[:-1]).casefold()]
        pages = max(1, (len(rows) + 29) // 30)
        page = min(max(1, page), pages)
        return render(request, 'provider_products.html', {'p':p, 'q':q, 'page':page, 'pages':pages,
                      'rows':rows[(page-1)*30:page*30], 'total':len(rows), 'variant_key':variant_key}, u)

    @app.get('/mappings/merchize/catalog')
    def merchize_catalog(request: Request, q: str = '', page: int = 1, u: User = Depends(operator)):
        from .merchize import Merchize
        from .providers import ProviderError
        page = max(1, min(page, 1000))
        params = {'page':page, 'limit':12}
        if q.strip():
            params['search'] = q.strip()[:120]
        products, error = [], ''
        try:
            data = Merchize().read('GET', '/product/catalog', params=params)
            if not isinstance(data, dict) or not isinstance(data.get('products'), list):
                raise ProviderError('Merchize did not return a catalog page.')
            products = [item for item in data['products'] if isinstance(item, dict) and item.get('sku')]
        except ProviderError as exc:
            error = str(exc)
        return render(request, 'provider_merchize_catalog.html', {'products':products, 'q':q,
                      'page':page, 'error':error}, u)

    @app.get('/mappings/new')
    def new_mapping(request: Request, provider: str = '', variant: str = '', code: str = '', fulfilled: str = '', u: User = Depends(operator), db: Session = Depends(get_db)):
        if provider == 'printify':
            return redirect('/mappings/printify/catalog')
        if provider in ('dreamship', 'printway'):
            return redirect('/mappings/assistant?provider=' + provider)
        if provider == 'merchize':
            options = [(vid,r) for vid,r in get_routes(db).items() if r['provider']=='merchize' and not r.get('changed')
                       and (not code or r['catalog']==code) and (not fulfilled or r['fulfilled']==fulfilled)]
            return render(request, 'provider_mapping.html', {'provider':provider, 'options':options, 'code':code, 'fulfilled':fulfilled}, u)
        if provider:
            p = custom(db, provider)
            if not variant:
                return redirect('/mappings/providers/' + p.key)
            row = next((v for v in json.loads(p.catalog) if variant_key(v)==variant), None)
            if not row:
                return redirect('/mappings/providers/' + p.key, 'The catalog changed. Select a current variant.')
            return render(request, 'provider_mapping.html', {'p':p, 'row':row, 'variant':variant}, u)
        return render(request, 'provider_mapping.html', {'cards':directory_cards(db, [])}, u)

    @app.post('/mappings/providers/{key}/map')
    def map_variant(key: str, request: Request, variant: str = Form(...), sku: str = Form(...),
                    verified: str = Form(''), csrf: str = Form(''), u: User = Depends(operator), db: Session = Depends(get_db)):
        guard(request, csrf)
        p = custom(db, key, True)
        row = next((v for v in json.loads(p.catalog) if variant_key(v)==variant), None)
        if not row:
            return redirect('/mappings/providers/' + key, 'The catalog changed. Select the variant again.')
        try:
            if verified != 'yes':
                raise ValueError('Confirm that the product, variant and print areas match.')
            approve_catalog_rule(db, p, row, sku.strip(), u)
            db.commit()
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            return render(request, 'provider_mapping.html', {'p':p, 'row':row, 'variant':variant, 'sku':sku,
                          'error':str(exc) if isinstance(exc, ValueError) else 'This SKU changed. Check its current mapping.'}, u, status_code=409)
        return redirect('/mappings?' + urlencode({'view':'mappings', 'q':sku.strip()}), 'Product mapping saved.')

    @app.post('/mappings/merchize/variant')
    def merchize_mapping(request: Request, tib_id: str = Form(...), sku: str = Form(...), verified: str = Form(''),
                         csrf: str = Form(''), u: User = Depends(operator), db: Session = Depends(get_db)):
        from .merchize_mapping import save_base
        from .providers import ProviderError
        guard(request, csrf)
        r = get_routes(db).get(tib_id)
        if not r or r.get('changed') or r['provider'] != 'merchize' or verified != 'yes':
            return redirect('/mappings/new?provider=merchize', 'Select and verify the original Merchize variant.')
        base = dict(base=r['base'], name=r['name'], provider='merchize', code=r['catalog'],
                    areas=r['print_areas'], variants=[r['variant']])
        try:
            save_base(db, u, {'base':base, 'skus':[sku.strip()]})
            db.commit()
        except (ValueError, ProviderError, IntegrityError) as exc:
            db.rollback()
            return redirect('/mappings/new?provider=merchize', str(exc) if not isinstance(exc, IntegrityError) else 'The mapping changed. Reload and try again.')
        return redirect('/mappings?' + urlencode({'view':'mappings','q':sku.strip()}), 'Merchize mapping verified and approved.')

    @app.post('/mappings/merchize/base')
    def merchize_base(request: Request, base_id: str = Form(...), name: str = Form(...), code: str = Form(...),
                      sku: str = Form(...), tib_id: str = Form(...), fulfilled: str = Form(...),
                      color: str = Form(''), size: str = Form(''), area_id: list[str] = Form(...),
                      position: list[str] = Form(...), label: list[str] = Form(...), width: list[int] = Form(...),
                      height: list[int] = Form(...), dpi: list[int] = Form(...), verified: str = Form(''),
                      csrf: str = Form(''), u: User = Depends(operator), db: Session = Depends(get_db)):
        from .merchize_mapping import save_base
        from .providers import ProviderError
        guard(request, csrf)
        try:
            if verified != 'yes' or not 1 <= len(area_id) <= 4:
                raise ValueError('Verify the source variant and all print areas.')
            areas = [list(a) for a in zip(area_id, position, label, width, height, dpi, strict=True)]
            base = dict(base=base_id.strip(), name=name.strip(), provider='merchize', code=code.strip(),
                        areas=areas, variants=[[tib_id.strip(), fulfilled.strip(), color.strip(), size.strip()]])
            save_base(db, u, {'base':base, 'skus':[sku.strip()]})
            db.commit()
        except (ValueError, ProviderError, IntegrityError) as exc:
            db.rollback()
            return redirect('/mappings/new?provider=merchize', str(exc) if not isinstance(exc, IntegrityError) else 'The mapping changed. Reload and try again.')
        return redirect('/mappings?' + urlencode({'view':'mappings','q':sku.strip()}), 'Merchize Product Base and SKU mapping saved.')
