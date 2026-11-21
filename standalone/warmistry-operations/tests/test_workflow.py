import json,os,hmac,hashlib,base64
from unittest.mock import patch
import httpx,pytest
from sqlalchemy import select
from app.ingestion import record_order
from app.models import Item,Order,Job,Mapping,User
from app.db import SessionLocal
from app.workflows import review_item,release_order,WorkflowError,apply_provider_status
from .test_ingestion import fixture_order

class FakeProvider:
    name='dreamship'
    def __init__(self):self.calls=0
    def create(self,ref,order,items):
        self.calls+=1;assert ref.startswith('WM-')
        assert items[0].reviewed is True
        return 'ds-1000'
    def get(self,j):return {'remote_id':j.remote_id,'status':'shipped','shipments':[{'number':'TRACK888','carrier':'USPS','url':'https://carrier.example.com/track'}]}

def prepare():
    with SessionLocal.begin() as db:
        db.add(Mapping(sku='ORN-PET-01',provider='dreamship',variant_id='12345',printarea_key='front'))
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

def test_uncertain_delivery_never_retries():
    oid,iid=prepare()
    class Failure(FakeProvider):
        def create(self,*args):
            self.calls+=1
            raise httpx.ReadTimeout('upstream failed')
    p=Failure()
    with patch('app.workflows.adapter',lambda name,client:p):
        with pytest.raises(WorkflowError):release_order(oid,'dreamship',1,client=p)
        with pytest.raises(WorkflowError):release_order(oid,'dreamship',1,client=p)
    assert p.calls==1
    with SessionLocal() as db:assert db.scalar(select(Job)).status=='uncertain'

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
    with SessionLocal() as db:assert db.scalar(select(User).where(User.email=='staff@example.com')).role=='staff'
    client.post('/logout',data={'csrf':token})
    token=re.search(r'name="csrf" value="([^"]+)"',client.get('/login').text).group(1)
    assert client.post('/login',data={'email':'staff@example.com','password':'AnotherStrongPassword#2026','csrf':token},follow_redirects=False).status_code==303
    assert client.get('/integrations',follow_redirects=False).status_code==403
    assert client.get('/orders').status_code==200

def test_reconcile_does_not_store_unverified_supplier_id():
    from app.workflows import reconcile
    oid,_=prepare()
    with SessionLocal.begin() as db:
        job=Job(order_id=oid,provider='dreamship',status='uncertain',external_ref='WM-REF-RECONCILE')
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
        def get(self,job):return {'remote_id':job.remote_id,'status':'shipped','shipments':[{'number':'NEWTRACK','carrier':'USPS'}]}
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
