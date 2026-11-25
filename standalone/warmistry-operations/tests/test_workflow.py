import json,os,hmac,hashlib,base64,re
from dataclasses import replace
from unittest.mock import patch
import httpx,pytest
from sqlalchemy import select
from app.ingestion import record_order
from app.models import DirectSku,Item,Order,Job,Mapping,User
from app.config import settings
from app.providers import Dreamship,ProviderError
from app.db import SessionLocal
from app.workflows import review_item,release_order,WorkflowError,apply_provider_status
from .test_ingestion import fixture_order

class FakeProvider:
    name='dreamship'
    def __init__(self):self.calls=0
    def prepare_create(self,ref,order,items,*,test_mode=None):
        assert ref == order.name
        assert items[0].reviewed is True
        return (ref,)
    def send_create(self,ref):
        self.calls+=1
        return 'ds-1000'
    def get(self,j):return {'remote_id':j.remote_id,'status':'shipped','shipments':[{'number':'TRACK888','carrier':'USPS','url':'https://carrier.example.com/track'}]}

@pytest.fixture(autouse=True)
def configured_mock_catalog(monkeypatch):
    monkeypatch.setattr('app.direct_fulfillment.settings', replace(settings, dreamship_token='mock-ds', printway_token='mock-pw'))


def prepare():
    with SessionLocal.begin() as db:
        db.add(Mapping(sku='ORN-PET-01',provider='dreamship',variant_id='12345',printarea_key='front'))
        db.add(DirectSku(shopify_sku='ORN-PET-01',provider='dreamship',provider_variant_id='12345',
                         printarea_keys_json='["front"]',confirmed=True))
        order=record_order(db,fixture_order())
        order_id=order.id;item_id=order.items[0].id
    with SessionLocal.begin() as db:review_item(db,item_id,1)
    return order_id,item_id

def test_human_qa_required_before_creating_provider_order():
    with SessionLocal.begin() as db:order=record_order(db,fixture_order());oid=order.id
    with pytest.raises(WorkflowError):release_order(oid,'dreamship',1,client=FakeProvider())
    with SessionLocal() as db:assert db.scalar(select(Job)) is None

def test_provider_send_once_and_tracking():
    oid,iid=prepare();p=FakeProvider()
    with patch('app.workflows.adapter',lambda name,client:p):
        jid=release_order(oid,'dreamship',1,client=p)
        assert p.calls==1
        with pytest.raises(WorkflowError):release_order(oid,'dreamship',1,client=p)
        assert p.calls==1
        assert apply_provider_status(jid,'in_production',[]) is True
        assert apply_provider_status(jid,'shipped',[{'number':'TRACK888','carrier':'USPS'}]) is True
        with SessionLocal() as db:
            job=db.get(Job,jid)
            assert job.status=='shipped'
            assert 'TRACK888' in job.tracking_json
            assert 'print/milo.png' in job.submitted_snapshot

def test_split_order_keeps_one_shopify_reference_at_each_supplier(monkeypatch):
    oid,iid = prepare()
    monkeypatch.setattr('app.dispatch_policy.settings', replace(settings,provider_test_mode=False))
    monkeypatch.setenv('ENABLE_LIVE_DISPATCH','true')
    with SessionLocal.begin() as db:
        order = db.get(Order,oid)
        order.name = '#WIT90003'
        first = db.get(Item,iid)
        second = Item(order_id=oid,shopify_id='split-line',sku='SPLIT-PW',remaining=1,
                      provider='printway',variant_id='234',designs_json=first.designs_json)
        db.add(DirectSku(shopify_sku='SPLIT-PW',provider='printway',provider_variant_id='234',fulfilled_sku='PW-SPLIT',
                         printarea_keys_json='["front"]',maker_location='VN',confirmed=True))
        db.add(second)
        db.flush()
        review_item(db,second.id,1)
        db.add(Job(order_id=oid,provider='dreamship',status='ready',external_ref='WM-OLD-UNSENT'))
    fake = FakeProvider()
    monkeypatch.setattr('app.workflows.adapter',lambda name,client:fake)
    ids = [release_order(oid,provider,1,client=fake,expected_mode='live') for provider in ('dreamship','printway')]
    with SessionLocal.begin() as db:
        db.get(Order,oid).name = '#RENAMED-AFTER-SEND'
    with SessionLocal() as db:
        assert [db.get(Job,jid).supplier_reference for jid in ids] == ['#WIT90003','#WIT90003']
        assert len(set(ids)) == 2 and fake.calls == 2


def test_dispatch_rejects_source_id_or_duplicate_reference_before_network(monkeypatch):
    oid,_ = prepare()
    fake = FakeProvider()
    monkeypatch.setattr('app.workflows.adapter',lambda name,client:fake)
    with SessionLocal.begin() as db:
        order = db.get(Order,oid)
        order.name = order.shopify_id
    with pytest.raises(WorkflowError,match='A Shopify order number is required'):
        release_order(oid,'dreamship',1,client=fake)
    with SessionLocal.begin() as db:
        db.get(Order,oid).name = '#WIT90004'
        other = Order(shopify_id='other-order',name='#WIT90004')
        db.add(other)
        db.flush()
        db.add(Job(order_id=other.id,provider='dreamship',status='submitted',
                   external_ref=Job.reference_key('dreamship',other.name)))
    with pytest.raises(WorkflowError,match='A dispatch already exists'):
        release_order(oid,'dreamship',1,client=fake)
    with SessionLocal() as db:
        assert fake.calls == 0 and not db.get(Order,oid).jobs


def test_uncertain_delivery_never_retries():
    oid,iid=prepare()
    class Failure(FakeProvider):
        def send_create(self,*args):
            self.calls+=1
            raise httpx.ReadTimeout('upstream failed')
    p=Failure()
    with patch('app.workflows.adapter',lambda name,client:p):
        with pytest.raises(WorkflowError):release_order(oid,'dreamship',1,client=p)
        with pytest.raises(WorkflowError):release_order(oid,'dreamship',1,client=p)
    assert p.calls==1
    with SessionLocal() as db:assert db.scalar(select(Job)).status=='uncertain'

@pytest.mark.parametrize('role',['operations','admin'])
def test_confirmation_sends_one_prepared_dreamship_order(auth, monkeypatch,role):
    client,_=auth
    oid,iid=prepare()
    with SessionLocal.begin() as db:
        db.scalar(select(User)).role=role
        order = db.get(Order,oid)
        order.name = '#WIT90001'
        shipping = json.loads(order.shipping_json)
        shipping.update(phone='+1 202-555-0107',order_contact_phone='+1 202-555-0186')
        order.shipping_json = json.dumps(shipping)
        approved_address=shipping['address1']
    calls=[]

    def handle(request):
        assert request.method=='POST'
        assert str(request.url)=='https://api.dreamship.com/v1/orders/'
        body=json.loads(request.content)
        calls.append(body)
        with SessionLocal.begin() as db:
            job=db.scalar(select(Job))
            assert job.status=='creating'
            assert body['reference_id']==job.supplier_reference=='#WIT90001'
            assert body['address']['street1']==approved_address
            assert body['address']['phone'] == '+1 202-555-0107'
            assert body['line_items']==[{'item_variant':12345,'quantity':1,'print_areas':[
                {'key':'front','url':'https://cdn.teeinblue.com/print/milo.png'}]}]
            assert body['test_order'] is True
            db.get(Item,iid).remaining=0
        return httpx.Response(201,json={'id':'DS-MOCK-42'})

    fake=replace(settings,dreamship_token='mock-token')
    monkeypatch.setattr('app.providers.settings',fake)
    monkeypatch.setattr('app.direct_fulfillment.settings',fake)
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        monkeypatch.setattr('app.workflows.adapter',lambda name,client:Dreamship(http))
        page=client.get(f'/orders/{oid}').text
        assert 'name="confirmation"' not in page and 'DIRECT SEND' not in page
        assert 'name="source_checked"' in page
        assert 'Confirm test dispatch' in page
        csrf=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
        form={'csrf':csrf,'provider':'dreamship','source_checked':'yes','expected_mode':'test'}
        assert client.post(f'/orders/{oid}/release',data={**form,'source_checked':''}).status_code==200
        assert not calls
        response=client.post(f'/orders/{oid}/release',data=form)
        assert response.status_code==200
        assert 'Provider order ID DS-MOCK-42' in response.text
        assert 'Test order' in response.text
        client.post(f'/orders/{oid}/release',data=form)
        assert len(calls)==1

def test_local_payload_error_leaves_no_claim(monkeypatch):
    oid,_=prepare()
    fake=replace(settings,dreamship_token='')
    monkeypatch.setattr('app.providers.settings',fake)
    with httpx.Client(transport=httpx.MockTransport(lambda request:pytest.fail('Unexpected provider request'))) as http:
        with pytest.raises(ProviderError,match='API key missing'):
            release_order(oid,'dreamship',1,client=http)
    with SessionLocal() as db:
        assert db.scalar(select(Job)) is None

def test_shopify_webhook_signature(client):
    raw=fixture_order()
    raw['id']=10001;raw['updated_at']='2026-11-21T03:00:00Z';raw['line_items']=[{'id':11,'sku':'ORN-PET-01','title':'Pet Ornament','quantity':1,'fulfillable_quantity':1,'properties':[{'name':'_tib_design_link_1','value':'https://cdn.teeinblue.com/print.png'}]}]
    raw.pop('lineItems');raw['financial_status']='PAID';raw['customer']={'id':'55','email':'anna@example.com','first_name':'Anna','last_name':'Smith'}
    raw['shipping_address']={'address1':'1 Main','city':'Boston','zip':'02101','country_code':'US'}
    body=json.dumps(raw).encode()
    base_headers={'X-Shopify-Shop-Domain':'warmistry-test.myshopify.com','X-Shopify-Topic':'orders/create','X-Shopify-Webhook-Id':'event-001'}
    assert client.post('/webhooks/shopify',content=body,headers=base_headers).status_code==401
    signature=base64.b64encode(hmac.new(b'test-shopify-signing-secret',body,hashlib.sha256).digest()).decode()
    r=client.post('/webhooks/shopify',content=body,headers={**base_headers,'X-Shopify-Hmac-Sha256':signature});assert r.status_code==200,r.text
    assert client.post('/webhooks/shopify',content=body,headers={**base_headers,'X-Shopify-Hmac-Sha256':signature}).json()['duplicate']
    with SessionLocal() as db:assert db.scalar(select(Order)).shopify_id=='gid://shopify/Order/10001'

def test_login_csrf_and_staff_restrictions(client):
    assert client.get('/orders',follow_redirects=False).status_code in (401,303)
    r=client.post('/login',data={'email':'owner@example.com','password':'VerySecurePassword#2026'})
    assert r.status_code==403
    import re
    token=re.search(r'name="csrf" value="([^"]+)"',client.get('/login').text).group(1)
    r=client.post('/login',data={'email':'owner@example.com','password':'VerySecurePassword#2026','csrf':token},follow_redirects=False)
    assert r.status_code==303
    assert client.get('/orders').status_code==200
    token=re.search(r'name="csrf" value="([^"]+)"',client.get('/staff').text).group(1)
    assert client.post('/staff',data={'name':'Staff','email':'staff@example.com','password':'AnotherStrongPassword#2026','csrf':token},follow_redirects=False).status_code==303
    with SessionLocal() as db:assert db.scalar(select(User).where(User.email=='staff@example.com')).role=='reviewer'
    client.post('/logout',data={'csrf':token})
    token=re.search(r'name="csrf" value="([^"]+)"',client.get('/login').text).group(1)
    assert client.post('/login',data={'email':'staff@example.com','password':'AnotherStrongPassword#2026','csrf':token},follow_redirects=False).status_code==303
    assert client.get('/integrations',follow_redirects=False).status_code==403
    assert client.get('/orders').status_code==200

@pytest.mark.parametrize(('stored','supplier_ref'), [
    ('WM-REF-RECONCILE','WM-REF-RECONCILE'),
    ('dreamship:#WIT90005','#WIT90005'),
])
def test_reconcile_does_not_store_unverified_supplier_id(stored,supplier_ref):
    from app.workflows import reconcile
    oid,_=prepare()
    with SessionLocal.begin() as db:
        job=Job(order_id=oid,provider='dreamship',status='uncertain',external_ref=stored)
        db.add(job);db.flush();jid=job.id
    class Reject:
        def get(self,job):
            assert job.remote_id=='WRONG-ID'
            return {'remote_id':'REAL-ID','status':'production','shipments':[]}
    with patch('app.workflows.adapter',lambda provider:Reject()):
        with pytest.raises(WorkflowError,match='mismatching'):
            reconcile(jid,'WRONG-ID',1)
    with SessionLocal() as db:
        fresh=db.get(Job,jid)
        assert fresh.remote_id==''
        assert fresh.status=='uncertain'
    class Valid:
        def get(self,job):return {'remote_id':job.remote_id,'external_ref':supplier_ref,'status':'shipped','shipments':[{'number':'NEWTRACK','carrier':'USPS'}]}
    with patch('app.workflows.adapter',lambda provider:Valid()):
        reconcile(jid,'VALID-123',1)
    with SessionLocal() as db:
        verified=db.get(Job,jid)
        assert verified.remote_id=='VALID-123'
        assert verified.status=='shipped'
        assert 'NEWTRACK' in verified.tracking_json


def test_rest_shopify_paid_normalized(client):
    from app.ingestion import record_order
    raw=fixture_order();raw['financial_status']='paid';raw.pop('displayFinancialStatus',None)
    with SessionLocal.begin() as db:
        o=record_order(db,raw)
        assert o.payment=='PAID'
