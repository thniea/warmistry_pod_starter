from app.ingestion import extract_designs,record_order,signature,obj
from app.db import SessionLocal
from app.models import Order,Item,Customer,Mapping
from sqlalchemy import select

def fixture_order():
    return {'id':'gid://shopify/Order/10001','name':'#10001','updatedAt':'2026-11-21T03:00:00Z','createdAt':'2026-11-21T02:00:00Z',
            'displayFinancialStatus':'PAID','displayFulfillmentStatus':'UNFULFILLED','email':'anna@example.com',
            'currentTotalPriceSet':{'shopMoney':{'amount':'24.99','currencyCode':'USD'}},
            'customer':{'id':'gid://shopify/Customer/55','displayName':'Anna Smith','defaultEmailAddress':{'emailAddress':'anna@example.com'}},
            'shippingAddress':{'name':'Anna Smith','firstName':'Anna','lastName':'Smith','address1':'1 Main St','city':'Boston','zip':'02101','provinceCode':'MA','countryCodeV2':'US'},
            'customAttributes':[],'lineItems':{'nodes':[{'id':'gid://shopify/LineItem/11','title':'Pet Christmas Ornament',
            'sku':'ORN-PET-01','variantTitle':'Ceramic / Round','currentQuantity':1,'unfulfilledQuantity':1,
            'customAttributes':[{'key':'Pet name','value':'Milo'},{'key':'_tib_design_link_1','value':'https://cdn.teeinblue.com/print/milo.png'}]}]}}

def test_teeinblue_design_from_shopify_properties():
    rows=[{'key':'_tib_design_link_1','value':'https://cdn.teeinblue.com/print/milo.png'}, {'key':'pet_name','value':'Milo'}]
    assert extract_designs(rows)==[{'key':'_tib_design_link_1','url':'https://cdn.teeinblue.com/print/milo.png'}]
    assert extract_designs([{'key':'_tib_design_link_1','value':'javascript:alert(1)'}])==[]

def test_upsert_is_idempotent_preserves_review_and_detects_change():
    with SessionLocal.begin() as db:
        db.add(Mapping(sku='ORN-PET-01',provider='dreamship',variant_id='12345',printarea_key='front'))
    with SessionLocal.begin() as db:
        order=record_order(db,fixture_order());assert order.id
    with SessionLocal.begin() as db:
        order=record_order(db,fixture_order());items=order.items
        assert len(items)==1
        assert items[0].provider=='dreamship'
        assert 'teeinblue' in items[0].designs_json
        items[0].reviewed=True;items[0].review_signature=signature(items[0])
    with SessionLocal.begin() as db:
        updated=fixture_order();updated['lineItems']['nodes'][0]['customAttributes'][0]['value']='Max'
        order=record_order(db,updated)
        assert order.items[0].reviewed is False
    with SessionLocal() as db:
        assert db.scalar(select(Customer).where(Customer.shopify_id=='gid://shopify/Customer/55')).email=='anna@example.com'
        assert db.scalar(select(Order).where(Order.name=='#10001')).payment=='PAID'

def test_guest_order_keeps_customer_and_new_address_requires_review():
    raw=fixture_order()
    raw.pop('customer')
    with SessionLocal.begin() as db:
        order=record_order(db,raw)
        cid=order.customer_id
        assert cid and db.get(Customer,cid).email==raw['email']
        item=order.items[0]
        item.reviewed=True
        item.review_signature=signature(item)
    with SessionLocal.begin() as db:
        raw['shippingAddress']['address1']='22 Example Lane'
        order=record_order(db,raw)
        assert order.customer_id==cid and not order.items[0].reviewed
        assert order.items[0].review_signature==''
        assert db.query(Customer).count()==1


def test_recipient_phone_then_order_contact_then_same_buyer(monkeypatch):
    from app.ingestion import shipping_phone
    from app.providers import Dreamship

    monkeypatch.setattr(Dreamship,'headers',lambda self:{})
    raw = fixture_order()
    raw['customer']['defaultPhoneNumber'] = {'phoneNumber':'+1 202-555-0101'}
    raw['phone'] = '+1 202-555-0102'
    raw['shippingAddress']['phone'] = '+44 7700 900123'
    with SessionLocal.begin() as db:
        order = record_order(db,raw)
        def check(expected):
            address = obj(order.shipping_json)
            assert shipping_phone(address) == expected
            payload = Dreamship().prepare_create('test',order,[])[2]['address']
            assert payload.get('phone','') == expected
            if not expected:
                assert 'phone' not in payload
        check('+44 7700 900123')
        raw['shippingAddress']['phone'] = None
        record_order(db,raw)
        check('+1 202-555-0102')
        raw.pop('phone')
        record_order(db,raw)
        check('+1 202-555-0101')
        raw['shippingAddress'].update(name='Other Recipient',firstName='Other',lastName='Recipient')
        record_order(db,raw)
        check('')


def test_sparse_sync_does_not_lose_or_move_recipient_phone():
    from app.ingestion import shipping_phone
    raw = fixture_order()
    raw['shippingAddress']['phone'] = '+1 202-555-0134'
    with SessionLocal.begin() as db:
        order = record_order(db,raw)
        raw['shippingAddress'].pop('phone')
        raw['phone'] = '+1 202-555-0102'
        record_order(db,raw,source='airtable')
        assert shipping_phone(obj(order.shipping_json)) == '+1 202-555-0134'
        raw['shippingAddress'].update(name='Gift Recipient',address1='20 Sample Ave')
        record_order(db,raw,source='airtable')
        assert shipping_phone(obj(order.shipping_json)) == '+1 202-555-0102'
