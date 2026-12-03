import json
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.artwork_gallery import design_cards
from app.db import SessionLocal
from app.ingestion import record_order
from app.models import DirectSku, Job, Mapping
from app.printify_catalog import check_connection, save_verified, verify_variant
from app.providers import ProviderError
from app.source_routing import directory, get_routes, source_for, store_directory
from .test_ingestion import fixture_order

SKU = '4nv_9_405'
BASE = {'provider':'printify', 'base':'77', 'name':'Round Ceramic', 'code':'1632',
        'variants':[['405','112959','Default','Round / One size']],
        'areas':[['1','front','Front',900,900,300],['2','back','Back',900,900,300]]}


def test_printify_exact_shop_variant_and_open_lines():
    route = directory([BASE])['405']
    product = {'id':'p1','blueprint_id':1632,'print_provider_id':39,'variants':[{'id':112959,'is_enabled':True}],
               'print_areas':[{'variant_ids':[112959],'placeholders':[{'position':'front'},{'position':'back'}]}]}
    slots = [{'position':k,'width':900,'height':900} for k in ('front','back')]
    catalog = {'variants':[{'id':112959,'placeholders':slots}]}
    with patch('app.printify_catalog.read', side_effect=[product,catalog]):
        assert verify_variant(route,'p1')=='39'
    with patch('app.printify_catalog.read', return_value=dict(product,blueprint_id=123)):
        with pytest.raises(ValueError,match='blueprint'):
            verify_variant(route,'p1')
    with patch('app.printify_catalog.read', side_effect=[product,{'variants':[]}]):
        with pytest.raises(ValueError,match='exact variant'):
            verify_variant(route,'p1')
    with SessionLocal.begin() as db:
        store_directory(db,directory([BASE]))
        data=fixture_order()
        data['lineItems']['nodes'][0]['sku']=SKU
        order=record_order(db,data)
        protected=fixture_order()
        protected['id']='gid://shopify/Order/2'
        protected['lineItems']['nodes'][0].update(sku=SKU,id='gid://shopify/LineItem/2')
        other=record_order(db,protected)
        other.items[0].reviewed=True
        matched=save_verified(db,SKU,route,'test',printer='39')
        assert matched==[(order.name,order.items[0].id)] and not other.items[0].provider
        assert order.items[0].blueprint_id=='1632' and order.items[0].print_provider_id=='39'
        assert not db.scalars(select(Job)).all()
        assert db.get(DirectSku,SKU).confirmed and db.get(Mapping,SKU).variant_id=='112959'
        fresh=fixture_order()
        fresh['id']='gid://shopify/Order/3'
        fresh['lineItems']['nodes'][0].update(sku=SKU,id='gid://shopify/LineItem/3')
        assert record_order(db,fresh).items[0].print_provider_id=='39'


def test_dreamship_size_only_area_survives_catalog_refresh():
    mug = dict(BASE,provider='dreamship',code='361',variants=[['405','5256','White','15oz']],
               areas=[['1','11oz','11oz',2742,1155,300],['2','15oz','15oz',2742,1275,300]])
    with SessionLocal.begin() as db:
        store_directory(db,directory([mug]))
        raw=fixture_order()
        line=raw['lineItems']['nodes'][0]
        line['sku']=SKU
        line['customAttributes']=[{'key':'_tib_design_link_15oz','value':'https://cdn.teeinblue.com/design.png'}]
        item=record_order(db,raw).items[0]
        save_verified(db, SKU, source_for(get_routes(db),SKU),'test',verified_areas=['15oz'])
        store_directory(db,directory([mug]))
        route=source_for(get_routes(db),SKU)
        assert route['areas']==['15oz'] and [a[1] for a in route['print_areas']]==['15oz']
        assert item.printarea_key=='15oz'
        assert [c['area'] for c in design_cards(item,route,db.get(DirectSku,SKU))]==['15oz']
        assert len(get_routes(db)['405']['print_areas'])==2


def test_shop_verified_without_orders_scope():
    with patch('app.printify_catalog.read',side_effect=[[{'id':1234}],{'data':[]},ProviderError('HTTP 403')]):
        msg=check_connection()
        assert 'product catalog verified' in msg and 'Order lookup unavailable' in msg


def test_manual_order_shows_verified_mapping_and_real_blockers(auth, monkeypatch):
    import re
    from app import order_actions
    from app.models import Order
    from app.order_status import current_status

    browser, _ = auth
    monkeypatch.setattr(order_actions, 'measure', lambda *args: (900, 900, 300, 'file'))
    monkeypatch.setattr(order_actions, 'reconcile_sources', lambda *args: [('Teeinblue', '')])
    with SessionLocal.begin() as db:
        store_directory(db, directory([BASE]))
        raw = fixture_order()
        line = raw['lineItems']['nodes'][0]
        line['sku'] = SKU
        order = record_order(db, raw)
        order.items[0].designs_json = json.dumps([{'key':side, 'url':f'https://cdn.teeinblue.com/{side}.png'}
                                                   for side in ('front', 'back')])
        save_verified(db, SKU, source_for(get_routes(db), SKU), 'test', printer='39')
        oid = order.id

    def checklist():
        page = browser.get(f'/orders/{oid}').text
        assert 'Open Printify orders' in page and 'Review in Printify' in page
        url = re.search(r'data-action-checks="([^"]+)"', page)[1]
        response = browser.get(url)
        assert response.status_code == 200 and 'data-order-decision' not in response.text
        return response.text, url.split('version=')[1]

    html, version = checklist()
    assert 'Confirmed for Printify' in html and 'check-error' not in html
    assert 'Manual fulfillment in Printify' in html and 'Needs attention' not in html
    page = browser.get(f'/orders/{oid}').text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
    response = browser.post(f'/orders/{oid}/decision', data=dict(csrf=csrf, version=version, proof='x', confirm='yes'), follow_redirects=False)
    assert response.status_code == 303 and 'Reload' in response.headers['location']
    with SessionLocal.begin() as db:
        assert db.scalar(select(Job)) is None and not db.get(Order, oid).items[0].reviewed
        assert not current_status(db.get(Order, oid)).key
    monkeypatch.setattr(order_actions, 'measure', lambda *args: (600, 300, 300, 'wrong'))
    html, _ = checklist()
    assert 'check-error' in html and 'This print area requires' in html and 'Needs attention' in html
    with SessionLocal.begin() as db:
        db.get(Mapping, SKU).print_provider_id = '99'
    html, _ = checklist()
    assert 'Verify the Printify product and variant.' in html and 'SKU mapping requires attention' in html


def test_reviewed_printify_dispatch_keeps_each_personalized_line(auth, monkeypatch):
    import base64
    import copy
    import httpx
    from dataclasses import replace
    from app import order_actions, providers, workflows
    from app.config import settings
    from app.printify_catalog import dispatch_setup
    from .test_order_actions import action_form

    browser, _ = auth
    payload = json.dumps({'scopes':['orders.read','orders.write'], 'exp':4102444800}).encode()
    token = 'test.' + base64.urlsafe_b64encode(payload).decode() + '.test'
    monkeypatch.setattr('app.printify_catalog.settings', replace(settings, printify_token=token))
    assert dispatch_setup() == ''
    monkeypatch.setattr('app.dispatch_policy.settings', replace(settings, provider_test_mode=False))
    monkeypatch.setenv('ENABLE_LIVE_DISPATCH', 'true')
    monkeypatch.setattr(order_actions, 'measure', lambda *args: (900, 900, 300, 'file'))
    monkeypatch.setattr(order_actions, 'reconcile_sources', lambda order, groups, http: [(p, '') for p in groups])
    requests = []
    def create(request):
        assert request.method == 'POST' and request.url.path == '/v1/shops/1234/orders.json'
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={'id':'pf-1'})
    client = httpx.Client(transport=httpx.MockTransport(create))
    monkeypatch.setattr(workflows, 'adapter', lambda p, _: providers.Printify(client))
    with SessionLocal.begin() as db:
        store_directory(db, directory([BASE]))
        raw = fixture_order()
        raw['shippingAddress'].update(name='Gift Recipient', firstName='', lastName='')
        raw['name'] = '#WIT1512'
        lines = raw['lineItems']['nodes']
        lines.extend([copy.deepcopy(lines[0]), copy.deepcopy(lines[0])])
        for n, line in enumerate(lines):
            line.update(id=f'gid://shopify/LineItem/{n+55}',sku=SKU,customAttributes=[
                {'key':'_tib_design_link_'+face, 'value':f'https://cdn.teeinblue.com/{n}-{face}.png'}
                for face in ('front','back')])
        order = record_order(db, raw)
        for n, item in enumerate(order.items):
            item.designs_json = json.dumps([{'key':face, 'url':f'https://cdn.teeinblue.com/{n}-{face}.png'}
                                           for face in ('front','back')])
        save_verified(db, SKU, source_for(get_routes(db), SKU), 'test', printer='39')
        oid = order.id
    html, form = action_form(browser, oid)
    assert 'value="printify_live"' in html and 'check-error' not in html
    browser.post(f'/orders/{oid}/decision',data=form)
    assert not requests
    form['confirm'] = 'printify_live'
    browser.post(f'/orders/{oid}/decision',data=form)
    browser.post(f'/orders/{oid}/decision',data=form)
    assert len(requests) == 1
    body = requests[0]
    assert body['external_id'] == '#WIT1512' and body['label'] == '#WIT1512'
    assert (body['address_to']['first_name'],body['address_to']['last_name']) == ('Gift','Recipient')
    assert len(body['line_items']) == 3
    for n, line in enumerate(body['line_items']):
        assert line == {'external_id':f'gid://shopify/LineItem/{n+55}', 'quantity':1,
                        'print_provider_id':39, 'blueprint_id':1632, 'variant_id':112959,
                        'print_areas':{face:f'https://cdn.teeinblue.com/{n}-{face}.png' for face in ('front','back')}}
    with SessionLocal() as db:
        job = db.scalar(select(Job))
        assert job.remote_id == 'pf-1' and job.status == 'submitted'
        assert json.loads(job.submitted_snapshot)['printify_production_consent']


def test_printify_duplicate_check_scans_all_pages_and_exact_references(monkeypatch):
    from app.dispatch_sources import CheckFailed, printify_check
    def row(n, **meta):
        return {'id':str(n), 'metadata':meta, 'line_items':[]}
    first = [row(n) for n in range(50)]
    last = row(50, shop_order_label='#WIT15120')
    def read(path, params, client):
        page = params['page']
        return dict(current_page=page, last_page=2, total=51, data=first if page==1 else [last])
    monkeypatch.setattr('app.printify_catalog.read', read)
    assert printify_check('#WIT1512', None) is None
    last['line_items'] = [{'metadata':{'title':'API #WIT1512 - ornament'}}]
    with pytest.raises(CheckFailed, match='already exists'):
        printify_check('#WIT1512', None)
    last.update(metadata={'shop_order_id':'gid'},line_items=[])
    with pytest.raises(CheckFailed, match='already exists'):
        printify_check('#WIT1512', None, 'gid')
    last['id'] = first[0]['id']
    with pytest.raises(CheckFailed, match='changed'):
        printify_check('#WIT1512', None)


def test_printify_stock_check_checks_each_mapped_variant_once(monkeypatch):
    from types import SimpleNamespace
    from app.dispatch_sources import CheckFailed, printify_order_check
    item = SimpleNamespace(provider='printify', remaining=1, blueprint_id='1632', print_provider_id='39', variant_id='112959')
    order = SimpleNamespace(dispatch_reference='#WIT1512', shopify_id='gid://shopify/Order/123', items=[item,item])
    monkeypatch.setattr('app.dispatch_sources.printify_check', lambda *args: None)
    with patch('app.printify_catalog.read',return_value={'variants':[{'id':112959}]}) as read:
        printify_order_check(order,None)
        read.assert_called_once_with('catalog/blueprints/1632/print_providers/39/variants.json',
                                     params={'show-out-of-stock':0}, client=None)
    with patch('app.printify_catalog.read',return_value={'variants':[]}):
        with pytest.raises(CheckFailed,match='unavailable'):
            printify_order_check(order,None)


def test_printify_poll_reads_tracking_and_external_reference():
    import httpx
    from types import SimpleNamespace
    from app.providers import Printify
    def detail(req):
        assert req.method == 'GET' and req.url.path == '/v1/shops/1234/orders/pf-id.json'
        return httpx.Response(200,json={'id':'pf-id', 'status':'fulfilled', 'metadata':{'shop_order_id':'#WIT1512'},
              'shipments':[{'number':'P123','carrier':'usps','delivered_at':'2026-11-29T10:00:00Z'}]})
    with httpx.Client(transport=httpx.MockTransport(detail)) as client:
        state = Printify(client).get(SimpleNamespace(remote_id='pf-id'))
    assert state['external_ref'] == '#WIT1512' and state['remote_id'] == 'pf-id'
    assert state['shipments'][0]['status'] == 'delivered'
