from dataclasses import replace
from unittest.mock import patch
import pytest
from sqlalchemy import select
from app import airtable
from app.db import SessionLocal
from app.models import Order,Item,Job

ORDERS=['Order ID','Order Number','Order Date','Customer Email','Customer Name','Customer Phone','Shipping Address1','Shipping City','Shipping State','Shipping Zip','Shipping Country Code','Total Price','Payment Status']
ITEMS=['Order','SKU','Product Name','Quantity','Design URL','Supplier']
PRODUCTS=['SKU','Supplier']
CUSTOMERS=['Customer Email','Customer Name','Customer Phone']
SCHEMA=[
 {'id':'tblorders','name':'[Sync] Orders','fields':[{'id':'fldO'+str(i),'name':x} for i,x in enumerate(ORDERS)]},
 {'id':'tblitems','name':'[Sync] Order items','fields':[{'id':'fldI'+str(i),'name':x} for i,x in enumerate(ITEMS)]},
 {'id':'tblproducts','name':'[Sync] Product Management','fields':[{'id':'fldP'+str(i),'name':x} for i,x in enumerate(PRODUCTS)]},
 {'id':'tblcustomers','name':'[Sync] Customer','fields':[{'id':'fldC'+str(i),'name':x} for i,x in enumerate(CUSTOMERS)]}
]
ORDER={'id':'recOrder001','createdTime':'2026-11-22T06:00:00.000Z','fields':{
 'Order ID':'991111','Order Number':'#991111','Order Date':'2026-11-22T06:00:00.000Z',
 'Customer Email':'sample@example.com','Customer Name':'Test Buyer','Customer Phone':'555-0100',
 'Shipping Address1':'10 Sample St','Shipping City':'Seattle','Shipping State':'WA',
 'Shipping Zip':'98101','Shipping Country Code':'US','Total Price':29.95,'Payment Status':'paid'
}}
ITEM={'id':'recItem001','fields':{'Order':['recOrder001'],'SKU':'ORN-PET-01',
 'Product Name':'Pet Memorial Ornament','Quantity':1,
 'Design URL':'https://files.teeinblue.com/print/final.png','Supplier':'Printify'}}
PRODUCT={'id':'recProduct001','fields':{'SKU':'ORN-PET-01','Supplier':'Printify'}}
CUSTOMER={'id':'recCustomer001','fields':{'Customer Email':'sample@example.com',
 'Customer Name':'Test Buyer','Customer Phone':'555-0100'}}

class FakeAirtable:
 def __init__(self,items=None,orders=None):
  self.calls=[]
  self.rows={'tblorders':orders if orders is not None else [ORDER],
             'tblitems':items if items is not None else [ITEM],
             'tblproducts':[PRODUCT],'tblcustomers':[CUSTOMER]}
 def schema(self):self.calls.append('schema');return SCHEMA
 def records(self,tid,max_pages):self.calls.append(tid);return self.rows[tid]

def configured():
 return replace(airtable.settings,airtable_token='pat_TEST_NEVER_REAL',
                airtable_base_id='appTest001',order_source='airtable')

def test_airtable_schema_uses_read_only_metadata():
 fake=FakeAirtable()
 with patch.object(airtable,'settings',configured()):result=airtable.describe(fake)
 assert result['configured'] and not result['issues']
 assert all(result['tables'][name]['found'] for name in ('orders','items','products','customers'))
 assert 'pat_TEST_NEVER_REAL' not in str(result)
 assert fake.calls==['schema']

def test_airtable_sync_preserves_manual_QA_and_does_not_create_supplier_jobs():
 fake=FakeAirtable()
 with patch.object(airtable,'settings',configured()):
  first=airtable.sync_airtable(client=fake,force=True)
  second=airtable.sync_airtable(client=fake,force=True)
 assert first['orders']==1 and second['orders']==1
 with SessionLocal() as db:
  rows=db.scalars(select(Order)).all()
  assert len(rows)==1
  order=rows[0]
  assert order.name=='#991111' and order.payment=='PAID'
  assert order.customer_email=='sample@example.com'
  assert 'Seattle' in order.shipping_json
  item=db.scalar(select(Item))
  assert item and not item.reviewed and item.provider==''
  assert 'teeinblue.com/print/final.png' in item.designs_json
  assert item.provider_hint.lower()=='printify'
  assert db.scalar(select(Job)) is None

def test_orphan_line_items_fail_closed():
 bad={**ITEM,'id':'recWrong','fields':{**ITEM['fields'],'Order':['recUnknown']}}
 with patch.object(airtable,'settings',configured()):
  with pytest.raises(airtable.AirtableError,match='matched'):
   airtable.sync_airtable(client=FakeAirtable(items=[bad]),force=True)
 with SessionLocal() as db:assert db.scalar(select(Order)) is None

def test_attachment_urls_are_normalized_without_download():
 bad={**ITEM,'fields':{**ITEM['fields'],'Design URL':[{'url':'https://airtableusercontent.com/temporary.png','filename':'temporary.png'}]}}
 maps={k:airtable._columns(k,t) for k,t in airtable._tables(SCHEMA).items()}
 data,issues=airtable.build_orders([ORDER],[bad],[PRODUCT],[CUSTOMER],maps)
 assert not issues['orphan_items'] and len(data)==1
 props=data[0]['lineItems']['nodes'][0]['customAttributes']
 assert any('temporary.png' in p.get('value','') for p in props)

def test_unmatched_order_stays_out_of_dashboard():
 other={**ORDER,'id':'recOrder002','fields':{**ORDER['fields'],'Order ID':'991112','Order Number':'#991112'}}
 with patch.object(airtable,'settings',configured()):
  result=airtable.sync_airtable(client=FakeAirtable(orders=[ORDER,other]),force=True)
 assert result['orders']==1 and result['skipped']==1

def test_reject_unconfigured_base():
 with patch.object(airtable,'settings',replace(configured(),airtable_token='')):
  assert airtable.sync_airtable()['status']=='not_configured'

def test_shipping_phone_column_wins_over_order_contact():
    fields = [{'id':'fldSP','name':'Shipping Phone'}, *SCHEMA[0]['fields']]
    maps = {'orders':airtable._columns('orders',{'fields':fields}),
            'items':airtable._columns('items',SCHEMA[1])}
    order = {**ORDER,'fields':{**ORDER['fields'],'Shipping Phone':'+1 202-555-0111'}}
    normalized,_ = airtable.build_orders([order],[ITEM],maps=maps)
    assert normalized[0]['shippingAddress']['phone'] == '+1 202-555-0111'
    assert normalized[0]['phone'] == ORDER['fields']['Customer Phone']
