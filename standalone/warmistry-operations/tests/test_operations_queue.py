from app.db import SessionLocal
from app.ingestion import record_order, review_form_signature, signature
from app.models import Order, TeeinblueFulfillment
from app.operations_queue import needs_attention, queue_counts
from sqlalchemy import select
from .test_ingestion import fixture_order


def test_queue_counts_held_and_financial_states():
    with SessionLocal.begin() as db:
        for n in range(6):
            raw=fixture_order()
            raw['id']+=str(n)
            raw['lineItems']['nodes'][0]['id']+=str(n)
            raw['displayFinancialStatus']='VOIDED' if n==1 else 'PAID'
            raw['displayFulfillmentStatus']='FULFILLED' if n==2 else 'UNFULFILLED'
            order=record_order(db,raw)
            if n>=3:
                db.add(TeeinblueFulfillment(order_id=order.id,blocks_dispatch=True,
                       status={3:'ready',4:'sent',5:'cancelled'}[n]))
        assert queue_counts(db).orders==1
        assert len(db.scalars(select(Order).where(needs_attention())).all())==1


def test_preview_refresh_keeps_approval_and_address_invalidates_open_form():
    with SessionLocal.begin() as db:
        raw=fixture_order()
        attrs=raw['lineItems']['nodes'][0]['customAttributes']
        attrs.append({'key':'Airtable Image Preview','value':'https://example.test/first'})
        order=record_order(db,raw,'airtable')
        item=order.items[0]
        item.reviewed=True
        item.review_signature=signature(item)
        viewed=review_form_signature(item)
        attrs[-1]['value']='https://example.test/refreshed'
        record_order(db,raw,'airtable')
        assert item.reviewed and review_form_signature(item)==viewed
        raw['shippingAddress']['address1']='New mock address'
        record_order(db,raw,'airtable')
        assert not item.reviewed and review_form_signature(item)!=viewed


def test_approved_mapping_protects_import_route_from_legacy_form(auth):
    import re
    from app.models import DirectSku, Mapping

    client, _ = auth
    sku = 'MOCK-ROUTE'
    with SessionLocal.begin() as db:
        db.add(DirectSku(shopify_sku=sku, provider='printway', confirmed=True,
                         provider_variant_id='123'))
        db.add(Mapping(sku=sku, provider='printway', variant_id='123'))
    page = client.get('/mappings')
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    res = client.post('/mappings', data={'csrf': csrf, 'sku': sku, 'provider': 'dreamship',
                                         'variant_id': '456'}, follow_redirects=False)
    assert res.status_code == 303
    with SessionLocal() as db:
        for route in (db.get(DirectSku, sku), db.get(Mapping, sku)):
            assert route.provider == 'printway'
        assert db.get(Mapping, sku).variant_id == '123'
