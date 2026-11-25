"""No real provider calls. Validate option B readiness, mapping, artwork and kill switch."""
import json
import re
from dataclasses import replace
from unittest.mock import patch
import httpx
from sqlalchemy import select
from app.config import settings
from app.db import SessionLocal
from app.models import DirectSku,Item,Job,Order,Mapping
from app.providers import Printway,validated_artworks
from app.direct_fulfillment import check
from app.workflows import release_order,WorkflowError
from .test_providers import ready

def test_preflight_printway_stops_unverified_supplier_sku():
    order=ready('printway')
    with SessionLocal() as db:
        report=check(db.get(Order,order.id),'printway',db)
    assert report['ok'] is False
    assert any('The direct Printway SKU mapping requires approval' in e for e in report['errors'])
    assert len(report['items'])==1

def test_two_sided_teeinblue_artwork_keys_are_normalized():
    order=ready('printway')
    with SessionLocal.begin() as db:
        i=db.get(Item,order.items[0].id)
        i.designs_json=json.dumps([
          {'key':'artwork_front','url':'https://cdn.example.com/front.png'},
          {'key':'artwork_back','url':'https://cdn.example.com/back.png'}])
        assert validated_artworks(i)=={
          'front':'https://cdn.example.com/front.png',
          'back':'https://cdn.example.com/back.png'}

def test_printway_payload_uses_approved_supplier_sku_not_shopify_sku():
    order=ready('printway')
    with SessionLocal.begin() as db:
        db.add(DirectSku(shopify_sku='ORN-PET-01',provider='printway',
            teeinblue_product_base_id='377197',teeinblue_variant_id='9340039',
            fulfilled_sku='10017849',fulfillment_catalog_id='CRORUS',
            provider_variant_id='PV-12345',
            printarea_keys_json='["front","back"]',maker_location='VN',
            product_location='PW-2',confirmed=True))
        i=db.get(Item,order.items[0].id)
        i.variant_id='PV-12345'
        i.designs_json=json.dumps([
          {'key':'artwork_front','url':'https://cdn.example.com/front.png'},
          {'key':'artwork_back','url':'https://cdn.example.com/back.png'}])
    calls=[]
    def handler(req):
        assert req.method=='POST'
        calls.append(json.loads(req.content))
        return httpx.Response(200,json={'result':{'order_id':'PW-TEST-001'}})
    client=httpx.Client(transport=httpx.MockTransport(handler))
    with patch('app.providers.settings',replace(settings,printway_token='mock-token')),patch.dict('os.environ',{'PRINTWAY_CREATE_PATH':'/orders/create'}):
        with SessionLocal() as db:
            o=db.get(Order,order.id);_ = o.items
            remote=Printway(client).create('WM-TEST-001',o,o.items)
    assert remote=='PW-TEST-001'
    line=calls[0]['order_items'][0]
    assert line['item_sku']=='10017849'
    assert line['variant_id']=='PV-12345'
    assert line['quantity']==1
    assert line['artwork_front']=='https://cdn.example.com/front.png'
    assert line['artwork_back']=='https://cdn.example.com/back.png'
    assert line['item_sku']!='ORN-PET-01'

def test_printway_confirmation_respects_both_flags_before_post(auth, monkeypatch, automatic_checks):
    from .test_order_actions import action_form
    browser,_=auth
    order=ready('printway')
    with SessionLocal.begin() as db:
        saved = db.get(Order,order.id)
        saved.name = '#WIT90002'
        saved.shipping_json = json.dumps({**json.loads(saved.shipping_json),'order_contact_phone':'+44 7700 900123'})
        db.add(DirectSku(shopify_sku='ORN-PET-01',provider='printway',fulfilled_sku='PW-TEST-SKU',
                         provider_variant_id='12345',printarea_keys_json='["front"]',
                         maker_location='VN',product_location='PW-2',confirmed=True))
    calls=[]

    def handle(request):
        assert request.method=='POST'
        assert request.url.path=='/v3/order/create-new-order'
        body=json.loads(request.content)
        assert body['order_id'] == '#WIT90002'
        assert body['shipping_phone'] == '+44 7700 900123'
        assert body['order_items'][0]['quantity']==1
        calls.append(body)
        return httpx.Response(200,json={'result':{'pw_order_id':'PW-MOCK-42'}})

    monkeypatch.setenv('PRINTWAY_CREATE_PATH','/order/create-new-order')
    monkeypatch.setenv('ENABLE_LIVE_DISPATCH','true')
    fake=replace(settings,printway_token='mock-token')
    for module in ('direct_fulfillment','main','providers','workflows','dispatch_policy'):
        monkeypatch.setattr(f'app.{module}.settings',fake)
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        monkeypatch.setattr('app.workflows.adapter',lambda name,client:Printway(http))
        page=browser.get(f'/orders/{order.id}').text
        csrf=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
        html, form = action_form(browser,order.id)
        assert 'Printway is disabled in test mode.' in html
        browser.post(f'/orders/{order.id}/decision',data=form)

        fake=replace(fake,provider_test_mode=False)
        for module in ('direct_fulfillment','main','providers','workflows','dispatch_policy'):
            monkeypatch.setattr(f'app.{module}.settings',fake)
        form['expected_mode']='live'
        monkeypatch.setenv('ENABLE_LIVE_DISPATCH','false')
        html, form = action_form(browser,order.id)
        assert 'Live dispatch is disabled.' in html
        browser.post(f'/orders/{order.id}/decision',data=form)
        assert not calls

        monkeypatch.setenv('ENABLE_LIVE_DISPATCH','true')
        _,form = action_form(browser,order.id)
        response=browser.post(f'/orders/{order.id}/decision',data=form)
        assert 'Provider order ID PW-MOCK-42' in response.text
        browser.post(f'/orders/{order.id}/decision',data=form)
        assert len(calls)==1

def test_admin_staging_does_not_auto_approve_mapping(auth):
    client,_=auth
    csrf=re.search(r'name="csrf" value="([^"]+)"',client.get('/mappings').text).group(1)
    response=client.post('/mappings/direct-printway',data={
       'csrf':csrf,'sku':'4nv_1020387_9340039',
       'teeinblue_product_base_id':'377197','teeinblue_variant_id':'9340039',
       'fulfilled_sku':'10017849','fulfillment_catalog_id':'CRORUS',
       'printarea_keys':'front,back','maker_location':'','product_location':'',
       'provider_variant_id':''},follow_redirects=False)
    assert response.status_code==303
    with SessionLocal() as db:
        row=db.get(DirectSku,'4nv_1020387_9340039')
        assert row and not row.confirmed
        assert db.get(Mapping,'4nv_1020387_9340039') is None

def test_readonly_preflight_contains_no_customer_data(auth):
    client,_=auth
    order=ready('printway')
    page=client.get(f'/orders/{order.id}/preflight/printway')
    assert page.status_code==200
    assert page.json()['ok'] is False
    assert 'anna@example.com' not in page.text
    assert '1 Main St' not in page.text

def test_no_live_dispatch_without_independent_flag():
    order=ready('dreamship')
    fake=replace(settings,provider_test_mode=False)
    with patch('app.workflows.settings',fake),patch('app.direct_fulfillment.settings',fake),patch.dict('os.environ',{
       'ENABLE_LIVE_DISPATCH':'false','PRINTIFY_MANUAL_APPROVAL_CONFIRMED':'true'}):
        try:
            release_order(order.id,'printify',actor_id=1)
        except WorkflowError as error:
            assert 'Printify direct dispatch is disabled' in str(error)
        else:
            raise AssertionError('Real supplier dispatch must be blocked')
    with SessionLocal() as db:
        assert db.scalars(select(Job)).first() is None

def test_release_requires_duplicate_check(auth):
    client,_=auth
    order=ready('dreamship')
    csrf=re.search(r'name="csrf" value="([^"]+)"',client.get(f'/orders/{order.id}').text).group(1)
    r=client.post(f'/orders/{order.id}/release',
        data={'csrf':csrf,'provider':'dreamship'})
    assert r.status_code==200
    assert 'Reload the order and complete the automatic checks before dispatch.' in r.text
    with SessionLocal() as db:
        assert db.scalar(select(Job)) is None
