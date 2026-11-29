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
