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

@pytest.mark.parametrize('returned_ref',['WM-REF','DIFFERENT'])
def test_printway_recovers_id_using_only_order_detail(returned_ref,monkeypatch):
    from app.providers import AmbiguousSend
    monkeypatch.setenv('PRINTWAY_DETAIL_PATH','/order/detail')
    methods=[]
    def handle(req):
        methods.append(req.method)
        if req.method=='POST':
            return httpx.Response(200,json={'success':True,'data':{'order_id':'WM-REF'}})
        assert req.url.path=='/v3/order/detail' and json.loads(req.content)=={'order_name':'WM-REF'}
        return httpx.Response(200,json={'data':{'order_name':returned_ref,'pw_order_id':'PW-42'}})
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        provider=Printway(http)
        if returned_ref=='WM-REF':
            assert provider.send_create(provider.base+'/order/create-new-order',{}, {'order_id':'WM-REF'})=='PW-42'
        else:
            with pytest.raises(AmbiguousSend):
                provider.send_create(provider.base+'/order/create-new-order',{}, {'order_id':'WM-REF'})
    assert methods==['POST','GET']


@pytest.mark.parametrize(('stored','reference','remote','nested'), [
    ('WM-REF','WM-REF','ds-555',True),
    ('dreamship:#WIT90001','#WIT90001','',False),
])
def test_webhook_dreamship_hmac_and_tracking(client,stored,reference,remote,nested):
    order=ready('dreamship')
    with SessionLocal.begin() as db:
        job=Job(order_id=order.id,provider='dreamship',status='submitted',external_ref=stored,remote_id='ds-555',submitted_snapshot='{}');db.add(job)
    parcel={'carrier':'USPS','tracking_number':'940001','tracking_url':'https://usps.example/track'}
    shipments={'fulfillments':[{'trackings':[parcel]}]} if nested else {'shipments':[parcel]}
    webhook={'id':remote,'reference_id':reference,'status':'shipped',**shipments}
    body=json.dumps(webhook).encode()
    assert client.post('/webhooks/dreamship',content=body).status_code==401
    sig=hmac.new(b'test-dreamship-signing-secret',body,hashlib.sha256).hexdigest()
    res=client.post('/webhooks/dreamship',content=body,headers={'X-Dreamship-Signature':sig})
    assert res.status_code==200,res.text
    with SessionLocal() as db:
        state=db.scalar(select(Job));assert state.status=='shipped'
        assert '940001' in state.tracking_json


def test_shipped_dreamship_order_recovers_late_fulfillment_tracking(auth, monkeypatch):
    from app.models import Activity
    from app.workflows import poll_tracking

    client, _ = auth
    order = ready('dreamship')
    with SessionLocal.begin() as db:
        db.add(Job(order_id=order.id, provider='dreamship', status='shipped', raw_status='fulfilled',
                   external_ref='WM-LEGACY', remote_id='42'))
    monkeypatch.setattr('app.providers.settings', replace(settings, dreamship_token='test'))
    parcel = {'tracking_number':'000123', 'carrier':'ups_mail_innovations', 'status':'transit',
              'carrier_url':'https://tracking.example/000123'}
    other = {'tracking_number':'000124', 'carrier':'USPS'}
    response = {'id':42, 'status':'fulfilled', 'fulfillments':[]}

    def detail(request):
        assert request.method == 'GET' and request.url.path == '/v1/orders/42/'
        return httpx.Response(200, json=response)

    with httpx.Client(transport=httpx.MockTransport(detail)) as http:
        def poll():
            assert poll_tracking(provider_client=http) == {'checked':1, 'errors':[]}
        poll()
        response['fulfillments'] = [{'trackings':[parcel]}, {'trackings':[other]}, {'trackings':[]}]
        poll()
        # A replay, duplicate order-level record and a later sparse result must keep both parcels.
        response['trackings'] = [parcel]
        poll()
        response['fulfillments'] = []
        poll()
    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.order_id == order.id))
        assert job.status == 'shipped' and job.remote_id == '42'
        assert json.loads(job.tracking_json) == [
            {'number':'000123','carrier':'UPS Mail Innovations','status':'transit','url':parcel['carrier_url']},
            {'number':'000124','carrier':'USPS','url':''}]
        updates = db.scalars(select(Activity).where(Activity.event == 'provider_update')).all()
        assert len(updates) == 1
    for suffix in ('', '?preview=true'):
        page = client.get(f'/orders/{order.id}{suffix}')
        assert page.status_code == 200
        assert 'UPS Mail Innovations' in page.text and 'transit' in page.text
        assert parcel['carrier_url'] in page.text and '000124' in page.text
        assert 'Awaiting tracking' not in page.text


def test_render_full_order_page_after_login(auth):
    client,_=auth
    order=ready('dreamship')
    r=client.get(f'/orders/{order.id}')
    assert r.status_code==200,r.text[:500]
    assert 'https://cdn.teeinblue.com/print/milo.png' in r.text
    assert 'data-action-checks=' in r.text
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

def test_worker_polls_both_suppliers_without_creating_orders(monkeypatch):
    from app.workflows import poll_tracking,apply_provider_status
    order=ready('dreamship')
    monkeypatch.setattr('app.providers.settings',replace(settings,dreamship_token='test',printway_token='test'))
    monkeypatch.setenv('PRINTWAY_DETAIL_PATH','/order/detail')
    with SessionLocal.begin() as db:
        for provider,remote in [('dreamship','42'),('printway','PW42')]:
            db.add(Job(order_id=order.id,provider=provider,status='submitted',remote_id=remote,external_ref=provider+'-ref'))
    def handle(req):
        assert req.method=='GET'
        if req.url.host=='apis.printway.io':
            assert req.url.path=='/v3/order/detail'
            assert json.loads(req.content)=={'pw_order_id':'PW42'}
            return httpx.Response(200,json={'success':True,'data':[{'pw_order_id':'PW42',
                'order_items':[{'order_status':'fulfilled'},{'order_status':'processing'}],
                'trackings':[{'tracking_number':'PKG-PW','tracking_url':'https://tracking.example/pw'}]}]})
        assert str(req.url)=='https://api.dreamship.com/v1/orders/42/'
        return httpx.Response(200,json={'id':42,'status':'accepted','trackings':[
            {'carrier':'usps','tracking_number':'PKG-DS','status':'pre_transit','carrier_url':'https://tracking.example/ds'}]})
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        assert poll_tracking(provider_client=http)=={'checked':2,'errors':[]}
    with SessionLocal() as db:
        ds=db.scalar(select(Job).where(Job.provider=='dreamship'))
        pw=db.scalar(select(Job).where(Job.provider=='printway'))
        assert ds.status=='accepted' and pw.status=='partial'
        assert 'PKG-PW' in pw.tracking_json
    apply_provider_status(ds.id,'partially_fulfilled',[{'number':'PKG-DS'},{'number':'SECOND'}],'42')
    apply_provider_status(ds.id,'submitted',[],'42')
    with SessionLocal() as db:
        ds=db.get(Job,ds.id)
        assert ds.status=='partial' and ds.raw_status=='partially_fulfilled'
        rows=json.loads(ds.tracking_json)
        assert rows[0]=={'number':'PKG-DS','carrier':'usps','status':'pre_transit','url':'https://tracking.example/ds'}
        assert rows[1]['number']=='SECOND'

def test_web_polls_only_missing_worker_provider_once(monkeypatch):
    from datetime import datetime,timezone
    from app.models import State
    from app.workflows import poll_on_web_if_needed
    order=ready('dreamship')
    monkeypatch.setattr('app.workflows.settings',replace(settings,dreamship_token='test',printway_token='test'))
    monkeypatch.setattr('app.providers.settings',replace(settings,dreamship_token='test'))
    with SessionLocal.begin() as db:
        db.add(State(key='supplier_tracking_last_poll',value=json.dumps({
            'checked_at':datetime.now(timezone.utc).isoformat(),'printway_configured':True,'dreamship_configured':False})))
        for provider in ('printway','dreamship'):
            db.add(Job(order_id=order.id,provider=provider,status='submitted',remote_id='42',external_ref=provider+'-test'))
    methods=[]
    def handle(req):
        methods.append(req.method)
        assert req.url.host=='api.dreamship.com'
        return httpx.Response(200,json={'id':'42','status':'accepted','trackings':[{'tracking_number':'DEMO-42'}]})
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        report=poll_on_web_if_needed(http)
        assert report['providers']==['dreamship'] and report['checked']==1 and report['errors']==0
        assert poll_on_web_if_needed(http) is None
    assert methods==['GET']


def test_historical_delivery_lookup_requires_exact_live_receipt(monkeypatch):
    from app.providers import Dreamship
    adapter = Dreamship()
    monkeypatch.setattr(adapter, 'headers', lambda:{})
    result = {'id':123,'reference_id':'#WIT1000','test_order':False,
              'fulfillments':[{'trackings':[{'tracking_number':'001234','status':'delivered'},
                                           {'tracking_number':'008898','status':'transit'}]}]}
    def respond(method, url, **kwargs):
        assert method == 'GET'
        if 'params' in kwargs:
            return {'data':[{'id':123,'reference_id':'#WIT1000'}]}
        return result
    monkeypatch.setattr(adapter, '_request', respond)
    assert adapter.delivered_by_reference('#WIT1000') == {'001234'}
    result['test_order'] = True
    assert not adapter.delivered_by_reference('#WIT1000')
    result.update(test_order=False,reference_id='#OTHER')
    assert not adapter.delivered_by_reference('#WIT1000')
