import re

from sqlalchemy import select

from app.db import SessionLocal
from app.ingestion import j, record_order
from app.models import Activity, DirectSku, Item, Mapping, Order, TeeinblueFulfillment
from app.teeinblue import merge_order
from .test_ingestion import fixture_order


def input_value(page, name):
    return re.search(r'name="' + name + r'" value="([^"]+)"',page).group(1)


def test_workbench_requires_current_design_then_verified_mapping(auth):
    client, _ = auth
    with SessionLocal.begin() as db:
        db.add(Mapping(sku='ORN-PET-01',provider='dreamship',variant_id='12345',printarea_key='front'))
        order = record_order(db,fixture_order())
        oid, iid = order.id, order.items[0].id
    path = f'/orders/{oid}'
    line = path + f'/items/{iid}'
    page = client.get(path).text
    csrf = input_value(page,'csrf')
    confirm = {'csrf':csrf,'confirm':'yes'}
    qa = {**confirm,'viewed_signature':input_value(page,'viewed_signature')}
    assert 'Check the design and confirm the provider mapping before approval.' in client.post(line+'/review',data=qa).text
    data = {**confirm,'design_key':input_value(page,'design_key')}
    assert 'Design check recorded.' in client.post(line+'/design-check',data=data).text
    client.post(line+'/design-check',data=data)
    assert 'Check the design and confirm the provider mapping before approval.' in client.post(line+'/review',data=qa).text
    with SessionLocal.begin() as db:
        assert len(db.scalars(select(Activity).where(Activity.event=='design_checked')).all()) == 1
        db.add(DirectSku(shopify_sku='ORN-PET-01',provider='dreamship',provider_variant_id='12345',
                         printarea_keys_json='["front"]',confirmed=True))
    assert 'Print file approved.' in client.post(line+'/review',data=qa).text
    with SessionLocal.begin() as db:
        item = db.get(Item,iid)
        item.designs_json = j([{'key':'front','url':'https://cdn.example.test/revised.png'}])
    assert 'The print file or page has changed' in client.post(line+'/review',data=qa).text
    assert 'Check the current file and personalization before confirming.' in client.post(line+'/design-check',data=data).text
    with SessionLocal.begin() as db:
        db.add(TeeinblueFulfillment(order_id=oid,status='partially_sent',blocks_dispatch=True))
    assert 'Reconcile the dispatched items with the source status.' in client.get(path).text


def test_profile_notes_and_personalization_remain_attributed_to_order(auth):
    client, _ = auth
    raw = fixture_order()
    raw['shippingAddress'].update(city='O Fallon',provinceCode='MO',phone='5550124321')
    raw['lineItems']['nodes'][0]['variantTitle']='4X3 INCHES / Default / 4X3 INCHES/TWO SIDES/HORIZONTAL'
    with SessionLocal.begin() as db:
        order = record_order(db,raw)
        oid = order.id
        order.internal_note = 'Legacy text'
    path = f'/orders/{oid}'
    page = client.get(path).text
    assert all(x in page for x in ('4×3 in','Two sides','Horizontal','O&#39;Fallon','•••-•••-4321','Milo'))
    assert 'Deliverability unverified.' in page
    csrf = input_value(page,'csrf')
    for note in ('First note','Second note'):
        page = client.post(path+'/note',data={'csrf':csrf,'note':note}).text
    assert page.index('Second note') < page.index('First note') < page.index('Legacy text')
    assert '<strong>Owner</strong>' in page
    result = merge_order({'shopify_order_id':'10001','items':[{'shopify_line_item_id':'11',
        'properties':[{'name':'Years','value':'2012 – 2026'},{'name':'_internal','value':'PRIVATE_FIELD'}]}]},oid,
        fulfillment_only=True)
    assert result['items'] == 1
    page = client.get(path).text
    assert '<td>Years</td><td>2012 – 2026</td>' in page and 'PRIVATE_FIELD' not in page
