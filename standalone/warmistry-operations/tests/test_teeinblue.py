"""Teeinblue Seller API uses only GET, exact IDs and preserves approval/supplier snapshots."""
import httpx
import pytest
from dataclasses import replace
from unittest.mock import patch
from sqlalchemy import select
from app import teeinblue
from app.ingestion import record_order
from app.db import SessionLocal
from app.models import Order, Item, Job
from .test_ingestion import fixture_order

def _settings():
    return replace(teeinblue.settings,teeinblue_api_key='only-for-test',
        teeinblue_order_url_template='https://api.teeinblue.com/openapi/v1/orders/{order_id}',
        shop_domain='warmistry-test.myshopify.com')

def _seller_doc():
    return {'data':{'order':{
       'id': 'teeinblue-internal-id',
       'shopify_order_id':'10001',
       'shop':'warmistry-test.myshopify.com',
       'shipping_address':{'address1':'1 Main St','city':'Boston','zip':'02101',
                           'country_code':'US','state_code':'MA'},
       'items':[{'sku':'ORN-PET-01','variant_title':'Ceramic / Round',
                 'design_urls':[{'key':'front','url':'https://cdn.teeinblue.com/prints/final.png'}],
                 'fulfillment':{'provider':'printify','catalog_id':'catalog-123'}}]
    }}}

def _insert():
    with SessionLocal.begin() as db:
        o=record_order(db,fixture_order())
        return o.id

def test_seller_enrichment_requires_exact_shopify_reference_and_sku():
    oid=_insert()
    with patch.object(teeinblue,'settings',_settings()):
        accepted=teeinblue.merge_order(_seller_doc(),oid)
    assert accepted['status']=='merged'
    with SessionLocal() as db:
        o=db.get(Order,oid)
        item=o.items[0]
        assert item.reviewed is False
        assert 'final.png' in item.designs_json
        assert item.provider == ''
        assert item.provider_hint == 'printify'
        assert item.catalog_id == 'catalog-123'
        assert o.shipping_json
    bad=_seller_doc()
    bad['data']['order']['shopify_order_id']='999999'
    with patch.object(teeinblue,'settings',_settings()):
        rejected=teeinblue.merge_order(bad,oid)
    assert rejected['status']=='unmatched_seller_order'

def test_duplicate_sku_never_guess_line():
    oid=_insert()
    with SessionLocal.begin() as db:
        db.add(Item(order_id=oid,shopify_id='gid://shopify/LineItem/other',
                    title='Same SKU',sku='ORN-PET-01',variant='Ceramic / Round',quantity=1))
    with patch.object(teeinblue,'settings',_settings()):
        result=teeinblue.merge_order(_seller_doc(),oid)
    assert result['items']==0
    with SessionLocal() as db:
        assert not any('final.png' in x.designs_json for x in db.get(Order,oid).items)

def test_supplier_job_snapshot_is_immutable_when_seller_data_changes():
    oid=_insert()
    with SessionLocal.begin() as db:
        job=Job(order_id=oid,provider='dreamship',status='shipped',
                external_ref='WM-TEST-TEE-IMMUTABLE',submitted_snapshot='immutable')
        db.add(job)
    with patch.object(teeinblue,'settings',_settings()):
        teeinblue.merge_order(_seller_doc(),oid)
    with SessionLocal() as db:
        job=db.scalar(select(Job))
        assert job.needs_attention is True
        assert job.submitted_snapshot == 'immutable'
        assert job.status == 'shipped'

class HTTP:
    def __init__(self, status=200, value=None):
        self.calls=[]
        self.status=status
        self.value=value or _seller_doc()
    def get(self,url,headers):
        self.calls.append((url,headers))
        return httpx.Response(self.status,json=self.value,request=httpx.Request('GET',url))

def test_seller_get_only_never_submit():
    _insert()
    stub=HTTP()
    with patch.object(teeinblue,'settings',_settings()):
        result=teeinblue.sync_teeinblue(max_orders=2,client=stub)
    assert result['status']=='ok' and result['matched']==1
    assert len(stub.calls)==1
    assert stub.calls[0][0]=='https://api.teeinblue.com/openapi/v1/orders/10001'

def test_wrong_host_or_unknown_template_is_blocked():
    with patch.object(teeinblue,'settings',replace(_settings(),
         teeinblue_order_url_template='https://example.com/orders/{order_id}')):
        with pytest.raises(teeinblue.TeeinblueSellerError):
            teeinblue._url('10001')
    with patch.object(teeinblue,'settings',replace(_settings(),
         teeinblue_order_url_template='https://api.teeinblue.com/{wrong}/{order_id}')):
        with pytest.raises(teeinblue.TeeinblueSellerError):
            teeinblue._url('10001')

def test_missing_seller_credentials_fail_closed():
    with patch.object(teeinblue,'settings',replace(_settings(),teeinblue_api_key='')):
        result=teeinblue.sync_teeinblue()
    assert result['status']=='missing_api_key'
