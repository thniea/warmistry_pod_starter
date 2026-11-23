import json,hmac,hashlib
from dataclasses import replace
from app.config import settings
from unittest.mock import patch
import httpx,pytest
from sqlalchemy import select
from app.models import Mapping,Job,Order
from app.db import SessionLocal
from app.ingestion import record_order
from app.workflows import review_item,release_order
from app.providers import Printify,Dreamship,Printway,ProviderError
from .test_ingestion import fixture_order

def ready(provider):
    with SessionLocal.begin() as db:
        db.add(Mapping(sku='ORN-PET-01',provider=provider,variant_id='12345',blueprint_id='100',print_provider_id='5',printarea_key='front',maker_location='VN',product_location='PW-2'))
        o=record_order(db,fixture_order());oid=o.id;iid=o.items[0].id
    with SessionLocal.begin() as db:review_item(db,iid,1)
    with SessionLocal() as db:
        o=db.get(Order,oid)
        _=o.items
        return o

@pytest.mark.skip(reason='Printify retired for new fulfillment; legacy adapter is not production-routed')
def test_printify_dynamic_design_payload():
    order=ready('printify');calls=[]
    def handler(req):
        calls.append({'url':str(req.url),'json':json.loads(req.content),'headers':dict(req.headers)})
        return httpx.Response(200,json={'id':'pf-order-111'})
    adapter=Printify(httpx.Client(transport=httpx.MockTransport(handler)))
    assert adapter.create('WM-EXTERNAL',order,order.items)=='pf-order-111'
    body=calls[0]['json']
    assert body['external_id']=='WM-EXTERNAL'
    assert body['line_items'][0]['print_areas']['front']=='https://cdn.teeinblue.com/print/milo.png'
    assert body['line_items'][0]['blueprint_id']==100
    assert body['address_to']['country']=='US'
    assert calls[0]['url'].endswith('/v1/shops/1234/orders.json')

def test_dreamship_test_mode_payload_and_tracking():
    order=ready('dreamship');calls=[]
    def handler(req):
        calls.append(json.loads(req.content))
        return httpx.Response(200,json={'id':'ds-111'})
    p=Dreamship(httpx.Client(transport=httpx.MockTransport(handler)))
    with patch('app.providers.settings',replace(settings,dreamship_token='test-token')):
        assert p.create('WM-TEST',order,order.items)=='ds-111'
    assert calls[0]['test_order'] is True
    assert calls[0]['line_items'][0]['print_areas']==[{'key':'front','url':'https://cdn.teeinblue.com/print/milo.png'}]

def test_printway_requires_confirmed_path_before_external_call():
    order=ready('printway')
    with patch.dict('os.environ',{'PRINTWAY_CREATE_PATH':''}):
        p=Printway(httpx.Client(transport=httpx.MockTransport(lambda req:pytest.fail('Must not call without confirmed path'))))
        with pytest.raises(ProviderError):p.create('WM-TEST',order,order.items)


def test_webhook_dreamship_hmac_and_tracking(client):
    order=ready('dreamship')
    with SessionLocal.begin() as db:
        job=Job(order_id=order.id,provider='dreamship',status='submitted',external_ref='WM-REF',remote_id='ds-555',submitted_snapshot='{}');db.add(job)
    webhook={'id':'ds-555','reference_id':'WM-REF','status':'shipped','shipments':[{'carrier':'USPS','tracking_number':'940001','tracking_url':'https://usps.example/track'}]}
    body=json.dumps(webhook).encode()
    assert client.post('/webhooks/dreamship',content=body).status_code==401
    sig=hmac.new(b'test-dreamship-signing-secret',body,hashlib.sha256).hexdigest()
    res=client.post('/webhooks/dreamship',content=body,headers={'X-Dreamship-Signature':sig})
    assert res.status_code==200,res.text
    with SessionLocal() as db:
        state=db.scalar(select(Job));assert state.status=='shipped'
        assert '940001' in state.tracking_json


def test_render_full_order_page_after_login(auth):
    client,_=auth
    order=ready('dreamship')
    r=client.get(f'/orders/{order.id}')
    assert r.status_code==200,r.text[:500]
    assert 'https://cdn.teeinblue.com/print/milo.png' in r.text
    assert 'Duyệt file in' in r.text
    assert 'Warmistry' in r.text

def test_different_design_faces_require_explicit_mapping():
    order=ready('dreamship')
    from app.providers import validated_artworks
    with SessionLocal.begin() as db:
        i=db.get(__import__('app.models',fromlist=['Item']).Item,order.items[0].id)
        i.designs_json=json.dumps([{'key':'_tib_design_link_1','url':'https://cdn.teeinblue.com/front.png'}, {'key':'_tib_design_link_2','url':'https://cdn.teeinblue.com/back.png'}])
        with pytest.raises(ProviderError,match='Multiple numbered'):
            validated_artworks(i)
        i.designs_json=json.dumps([{'key':'front','url':'https://cdn.teeinblue.com/front.png'},{'key':'back','url':'https://cdn.teeinblue.com/back.png'}])
        assert validated_artworks(i)=={'front':'https://cdn.teeinblue.com/front.png','back':'https://cdn.teeinblue.com/back.png'}
