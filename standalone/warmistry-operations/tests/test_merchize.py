import json
import re
from dataclasses import replace
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.ingestion import record_order
from app.merchize import Merchize, release_import
from app.merchize_mapping import save_base
from app.models import DirectSku, Job, Mapping, State, User
from app.providers import AmbiguousSend, ProviderError
from app.source_routing import CATALOG, directory, get_routes, store_directory
from .test_ingestion import fixture_order

SKU = '4nv_1112279_9535609'
VENDOR_SKU = 'STPPVN000000FA91'
BASE = {'base':'387958','provider':'merchize','name':'Custom shape Plush Pillow','code':'STPPVN',
        'areas':[['1117505','front','14x14 - front',4000,4000,300]],
        'variants':[['9535609',VENDOR_SKU,'Default','14x14 Inches']]}
PAYLOAD = {'base':BASE, 'skus':[SKU]}


def supplier():
    vendor = Mock()
    vendor.catalog.return_value = {'sku':'STPPVN','variants':[{'_id':'catalog-variant-id','sku':VENDOR_SKU}]}
    return vendor


def test_mapping_merges_only_selected_variants(auth, monkeypatch):
    vendor = supplier()
    monkeypatch.setattr('app.merchize_mapping.Merchize',lambda:vendor)
    with SessionLocal.begin() as db:
        store_directory(db,directory([{**BASE,'provider':'printway','base':'1234','variants':[['999','111','White','Round']]}]))
    browser,_=auth
    token=re.search(r'name="csrf" value="([^"]+)"',browser.get("/mappings").text).group(1)
    result=browser.post('/mappings/direct-merchize',data={'source':json.dumps(PAYLOAD),'verified':'yes','csrf':token})
    assert 'Approved 1 Merchize SKU mappings' in result.text
    with SessionLocal() as db:
        row=db.get(DirectSku,SKU)
        assert row.confirmed and row.fulfilled_sku==VENDOR_SKU and row.provider_variant_id=='catalog-variant-id'
        assert db.get(Mapping,SKU).variant_id=='catalog-variant-id'
        assert not get_routes(db)['999'].get('changed')
        assert not db.scalars(select(Job)).all()
    vendor.catalog.return_value={'variants':[]}
    other={**PAYLOAD,'skus':['4nv_2222_9535609']}
    result=browser.post('/mappings/direct-merchize',data={'source':json.dumps(other),'verified':'yes','csrf':token})
    assert 'Merchize mapping blocked' in result.text
    with SessionLocal() as db:
        assert not db.get(DirectSku,other['skus'][0])


def test_dispatch_uses_approved_catalog_sku_and_separate_artwork(monkeypatch):
    monkeypatch.setattr('app.merchize.settings',replace(settings,merchize_base='https://bo-test.merchize.com/store/bo-api',merchize_token='fixture'))
    with SessionLocal.begin() as db:
        save_base(db,db.get(User,1),PAYLOAD,supplier())
    with SessionLocal.begin() as db:
        order=record_order(db,fixture_order())
        item=order.items[0]
        item.sku=SKU
        item.variant_id='catalog-variant-id'
        item.preview_url='https://cdn.example.com/preview.jpg'
        sent=[]
        def handler(req):
            body=json.loads(req.content)
            sent.append(body)
            assert req.url.path.endswith('/order/external/orders/catalog')
            return httpx.Response(200,json={'success':True,'data':{'_id':'import1','data':body}})
        api=Merchize(httpx.Client(transport=httpx.MockTransport(handler)))
        packet=api.prepare_create('#WIT123',order,[item])
        assert api.send_create(*packet)=='import:import1'
        row=sent[0]['items'][0]
        assert row['sku']==SKU and row['merchize_sku']==VENDOR_SKU
        assert row['design_front'].endswith('milo.png') and row['image'].endswith('preview.jpg')
        assert sent[0]['order_id']=='#WIT123'
        with pytest.raises(AmbiguousSend):
            api=Merchize(httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(200,json={'success':True,'data':{'_id':'wrong'}}))))
            api.send_create(*packet)


def test_search_and_progress_fail_closed():
    api=Merchize()
    api.read=Mock(return_value=[])
    api.check_unused('#WIT123')
    queried = [call.kwargs['json']['orders'] for call in api.read.call_args_list]
    assert queried == [[{'external_number':'#WIT123'}], [{'external_number':'WIT123'}]]
    api.read.return_value=[{'code':'RB-X','external_number':'#WIT123','identifier':'other'}]
    job=Job(provider='merchize',status='submitted',external_ref='merchize:#WIT123',remote_id='import:x')
    with pytest.raises(ProviderError):api.get(job)
    with pytest.raises(ProviderError):api.check_unused('#WIT123')
    identity={'code':'RB-X','external_number':'#WIT123','identifier':'warmistry'}
    api.read.side_effect=[[identity],[{**identity,'order_progress':[{'event':'delivered','status':'pending'}]}],
                          [{'name':'RB-X-F1','has_tracking':True,'tracking_number':'123'}]]
    result=api.get(job)
    assert result['status']=='submitted' and result['shipments'][0]['tracking_number']=='123'


def test_real_store_order_absence_and_alias_collision(monkeypatch):
    monkeypatch.setattr('app.merchize.settings', replace(settings,
                        merchize_base='https://bo-test.merchize.com/store/bo-api', merchize_token='fixture'))
    missing = {'success': False, 'message': 'Order does not exist'}
    replies = {'#WIT123': (200, missing), 'WIT123': (200, missing)}

    def handler(request):
        assert request.url.path.endswith('/order/external/orders/list-orders-detail')
        [order] = json.loads(request.content)['orders']
        status, body = replies[order['external_number']]
        return httpx.Response(status, json=body)

    api = Merchize(httpx.Client(transport=httpx.MockTransport(handler)))
    api.check_unused('#WIT123')
    replies['WIT123'] = (200, {'success': True, 'data': [{'code': 'EXISTING'}]})
    with pytest.raises(ProviderError, match='existing'):
        api.check_unused('#WIT123')
    for rejected in [(200, {'success': False, 'message': 'Unauthorized'}), (403, missing)]:
        replies['#WIT123'] = rejected
        with pytest.raises(ProviderError):
            api.search_orders(['#WIT123'])


def test_manual_production_push_only_once(monkeypatch):
    monkeypatch.setattr('app.dispatch_policy.settings',replace(settings,provider_test_mode=False))
    monkeypatch.setenv('ENABLE_LIVE_DISPATCH','true')
    with SessionLocal.begin() as db:
        order=record_order(db,fixture_order())
        ref=order.dispatch_reference
        job=Job(provider='merchize',order_id=order.id,external_ref='merchize:'+ref,remote_id='import:xyz',status='submitted',
                submitted_snapshot=json.dumps({'items':[{'sku':SKU,'quantity':1}],'test_order':False}))
        db.add(job);db.flush();jid=job.id
    vendor=supplier()
    detail={'code':'RX-123','external_number':ref,'identifier':'warmistry','order_status':'unfulfilled','fulfill_manually':True,
            'items':[{'sku':SKU,'quantity':1}]}
    vendor.matched_order.return_value=None
    assert 'processing' in release_import(jid,1,vendor)
    assert not vendor._request.called
    vendor.matched_order.return_value=detail
    vendor.read.return_value=detail
    vendor._request.return_value={'success':True}
    assert 'confirmed' in release_import(jid,1,vendor)
    with pytest.raises(ProviderError):release_import(jid,1,vendor)
    assert vendor._request.call_count==1
