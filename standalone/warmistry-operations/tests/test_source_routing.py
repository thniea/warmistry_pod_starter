import copy
import json

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.ingestion import record_order
from app.models import DirectSku, Job, Mapping, Order, User
from app.source_routing import directory, reconcile_orders, store_directory

BASE = dict(base='330', provider='Printway', code='TEST', name='Ceramic',
            variants=[['45', '77', 'White', 'Round']], areas=[['17', 'artwork_front', 'front', '898','898','300']])
LEGACY = dict(BASE, base='331', provider='Printify', variants=[['46', '78', 'White', 'Round']])
def raw():
    return dict(id='gid://shopify/Order/1', name='#T', line_items=[
        dict(id='1',sku='4nv_100_45',quantity=1),dict(id='2',sku='4nv_100_46',quantity=1),
        dict(id='3',sku='not-a-campaign',quantity=1)])

def test_reuse_source_and_historical_lines_without_dispatch():
    with SessionLocal.begin() as db:
        record_order(db, raw())
        db.add(DirectSku(shopify_sku='4nv_99_45',provider='printway',teeinblue_product_base_id='330',
                         teeinblue_variant_id='45',fulfilled_sku='PW-R',fulfillment_catalog_id='TEST',
                         provider_variant_id='77',printarea_keys_json='["front"]',maker_location='US',confirmed=True))
        db.flush()
        store_directory(db,directory([BASE,LEGACY]))
        user=db.scalar(select(User))
        r=reconcile_orders(db,user)
        assert r['results']=={'mapped':1,'legacy':1,'missing':1}
        order=db.scalar(select(Order))
        assert [(i.provider_hint,i.provider,i.reviewed) for i in order.items]==[
            ('printway','printway',False),('printify','',False),('','',False)]
        assert db.get(Mapping,'4nv_100_45').variant_id=='77'
        assert db.get(DirectSku,'4nv_100_45').confirmed
        assert reconcile_orders(db,user)==r
        assert db.scalar(select(func.count()).select_from(Job))==0
        changed=copy.deepcopy(BASE)
        changed['areas'][0][3]='500'
        store_directory(db,directory([changed,LEGACY]))
        assert reconcile_orders(db,user)['results']['conflict']==1
        assert db.get(DirectSku,'4nv_100_45').confirmed

def test_new_line_from_source_without_verified_mapping():
    with SessionLocal.begin() as db:
        store_directory(db,directory([BASE,LEGACY]))
        order=record_order(db,raw())
        assert order.items[0].provider=='printway'
        assert not order.items[0].variant_id
        assert order.items[1].provider_hint=='printify' and not order.items[1].provider
        assert not db.get(DirectSku,'4nv_100_45')
    with pytest.raises(ValueError):
        directory([BASE,BASE])

def test_admin_catalog_import_renders_original_provider_and_csv(auth):
    import re
    client,_=auth
    with SessionLocal.begin() as db:
        record_order(db,raw())
    page=client.get('/mappings')
    csrf=re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    response=client.post('/mappings/teeinblue-sources',data={'csrf':csrf},
                         files={'catalog':('bases.json',json.dumps([BASE,LEGACY]),'application/json')})
    assert response.status_code==200 and 'Printify 1' in response.text
    assert 'PRINTIFY' in client.get('/orders').text
    detail=client.get('/orders/1').text
    assert 'Original provider in Teeinblue' in detail and '331' in detail
    export=client.get('/mappings/export.csv').text
    assert '4nv_100_46,331,46,printify,TEST' in export and 'NEEDS REVIEW' in export
