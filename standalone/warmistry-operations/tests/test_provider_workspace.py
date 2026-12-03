import json
import re
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app import provider_feeds as feeds
from app.db import SessionLocal
from app.ingestion import record_order
from app.models import CatalogProvider, DirectSku, Job, Mapping, User
from app.provider_workspace import variant_key
from .test_ingestion import fixture_order


def csrf(browser):
    return re.search(r'name="csrf" value="([^"]+)"', browser.get('/mappings').text).group(1)


def upload(browser, data, body=feeds.SAMPLE):
    return browser.post('/mappings/providers/connect', data={**data,'mode':'file'},
                        files={'catalog':('catalog.csv', body, 'text/csv')})


def test_connect_file_and_map_on_existing_and_future_orders(auth):
    browser, _ = auth
    token = csrf(browser)
    data = {'csrf':token, 'name':'Other Printer'}
    with SessionLocal.begin() as db:
        order = record_order(db, fixture_order())
        sku = order.items[0].sku
    page = upload(browser, data)
    assert page.status_code == 200 and 'Map variant' in page.text
    row = feeds.parse_catalog(feeds.SAMPLE.encode())[0]
    path = '/mappings/providers/other-printer'
    form = {'variant':variant_key(row), 'sku':sku, 'verified':'yes', 'csrf':token}
    assert browser.post(path+'/map', data={**form,'csrf':'invalid'}).status_code == 403
    assert browser.post(path+'/map', data={**form,'verified':''}).status_code == 409
    assert 'Product mapping saved' in browser.post(path+'/map', data=form).text
    assert sku in browser.get('/mappings?view=mappings&provider=other-printer').text
    assert 'Catalog-only fulfillment' in browser.get('/orders/1').text
    with SessionLocal.begin() as db:
        assert db.get(DirectSku,sku).confirmed and db.get(Mapping,sku).variant_id=='MUG-W11'
        fresh = fixture_order()
        fresh['id'] = 'gid://shopify/Order/extra'
        fresh['lineItems']['nodes'][0]['customAttributes'].append({'key':'_tib_provider','value':'Other Printer'})
        fresh['lineItems']['nodes'][0]['id'] = 'gid://shopify/LineItem/extra'
        assert record_order(db,fresh).items[0].provider=='other-printer'
        assert not db.scalars(select(Job)).all()
    assert upload(browser, data).status_code == 400
    assert upload(browser, {**data,'provider':'other-printer'}, feeds.SAMPLE.replace('WHITE-11','CHANGED')).status_code == 400
    assert 'WHITE-11' in browser.get(path).text
    assert 'No matching variants' in browser.get(path+'?q=missing').text


def test_feed_credentials_refresh_and_reconnect(auth):
    browser, _ = auth
    token = csrf(browser)
    rows = feeds.parse_catalog(feeds.SAMPLE.encode())
    args = {'csrf':token,'mode':'feed','name':'Feed Printer','url':'https://print.example/catalog',
            'auth':'bearer','token':'fixture-private-token'}
    with patch('app.provider_feeds.fetch_catalog', return_value=rows) as fetch:
        result = browser.post('/mappings/providers/connect',data=args)
        assert result.status_code==200 and 'fixture-private-token' not in result.text
        with SessionLocal() as db:
            assert 'fixture-private-token' not in db.get(CatalogProvider,'feed-printer').connection
        assert browser.post('/mappings/providers/feed-printer/refresh',data={'csrf':token}).status_code==200
        assert fetch.call_args.args[:3] == (args['url'],args['auth'],args['token'])
        browser.post('/mappings/providers/connect',data={**args,'provider':'feed-printer','url':'','token':''})
        assert fetch.call_args.args[:3] == (args['url'],args['auth'],args['token'])
        changed = {**args,'provider':'feed-printer','url':'https://different.example/catalog','token':''}
        browser.post('/mappings/providers/connect',data=changed)
        assert not fetch.call_args.args[2]


def test_manager_can_map_but_cannot_connect(auth):
    browser, _ = auth
    token = csrf(browser)
    with SessionLocal.begin() as db:
        db.get(User,1).role = 'operations'
    page = browser.get('/mappings')
    assert 'Add product mapping' in page.text and 'Add provider</a>' not in page.text
    assert browser.get('/mappings/providers/new').status_code==403
    assert upload(browser,{'name':'No write','csrf':token}).status_code==403


def test_custom_fields_and_atomic_invalid_feed():
    source = {'data':{'rows':[{'product':{'id':120,'title':'Pillow'},'id':17,'code':'P17','sides':['front','back']}]}}
    schema = feeds.feed_schema('data.rows',['product.id','product.title','id','code','sides'])
    row, = feeds.parse_catalog(json.dumps(source).encode(), schema)
    assert row['variant_id']=='17' and row['print_areas']==['front','back']
    with pytest.raises(ValueError):
        feeds.parse_catalog(feeds.SAMPLE.encode()+feeds.SAMPLE.split('\r\n')[1].encode())
    with patch('app.provider_feeds.socket.getaddrinfo',return_value=[(0,0,0,'',('127.0.0.1',443))]):
        with pytest.raises(ValueError,match='public address'):
            feeds.fetch_catalog('https://printer.example/catalog','none','')


def test_browse_merchize_then_map_selected_supplier_variant(auth):
    browser, _ = auth
    with patch('app.catalog_gallery.merchize_storefront', return_value={}), \
         patch('app.merchize.Merchize.read', return_value={'products':[{'sku':'STPPVN', 'name':'Plush',
              'variants':[{'_id':'vendor-id', 'sku':'STPPVN12'}]}]}) as read:
        page = browser.get('/mappings/merchize/catalog?q=STPPVN')
        assert page.status_code==200 and 'Map variant' in page.text and 'STPPVN12' in page.text
        assert read.call_args.args == ('GET','/product/catalog')
    form = browser.get('/mappings/new?provider=merchize&code=STPPVN&fulfilled=STPPVN12')
    assert 'name="fulfilled" value="STPPVN12"' in form.text
