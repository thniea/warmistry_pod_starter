"""Teeinblue Seller API uses only GET, exact IDs and preserves approval/supplier snapshots."""
import httpx
import pytest
from dataclasses import replace
from unittest.mock import patch
from sqlalchemy import select
from app import teeinblue
from app.ingestion import obj, record_order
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
       'shipping_address':{'address1':'1 Main St','city':'Boston','zip':'02101','phoneNumber':'+1 202-555-0108',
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
        assert obj(o.shipping_json)['phone'] == '+1 202-555-0108'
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
    assert stub.calls[0][0]=='https://api.teeinblue.com/openapi/v1/orders/10001?include_customization=1'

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


def test_actual_seller_json_enriches_shipping_and_merchant_provider_hint():
    """Real Teeinblue Seller structure: address, platform_order_id, fulfiller, print_areas."""
    from app.ingestion import obj
    oid=_insert()
    incoming={'platform_order_id':'10001','platform_domain':'warmistry-test.myshopify.com',
       'address':{'name':'Anna Smith','address1':'1 Main St','city':'Boston','zip':'02101',
                  'province_code':'MA','country_code':'US'},
       'line_items':[{'sku':'ORN-PET-01','fulfiller':'Printify',
                      'print_areas':[{'key':'front','url':'https://cdn.teeinblue.com/real.png'}]}]}
    with patch.object(teeinblue,'settings',_settings()):
        result=teeinblue.merge_order(incoming,oid)
    assert result['status']=='merged'
    assert result['address'] is True
    with SessionLocal() as db:
        order=db.get(Order,oid)
        ship=obj(order.shipping_json)
        assert ship['countryCodeV2']=='US' and ship['zip']=='02101'
        item=order.items[0]
        assert item.provider_hint=='printify'
        assert 'real.png' in item.designs_json
        assert not item.reviewed
        customer=order.customer_id and db.get(__import__('app.models',fromlist=['Customer']).Customer,order.customer_id)
        assert customer is not None
        assert obj(customer.address_json).get('city')=='Boston'


def test_airtable_sync_does_not_erase_teeinblue_structured_address():
    from app.ingestion import obj
    from app.models import Customer
    oid=_insert()
    seller={'platform_order_id':'10001','address':{'address1':'1 Main St',
            'city':'Boston','zip':'02101','country_code':'US'},
            'line_items':[{'sku':'ORN-PET-01','fulfiller':'Dreamship'}]}
    with patch.object(teeinblue,'settings',_settings()):
        teeinblue.merge_order(seller,oid)
    with SessionLocal.begin() as db:
        order=fixture_order()
        order['shippingAddress']={'name':'Anna Smith','address1':'1 Main St, Boston, MA 02101, US'}
        record_order(db,order,source='airtable')
    with SessionLocal() as db:
        stored=db.get(Order,oid)
        assert obj(stored.shipping_json)['city']=='Boston'
        cust=db.get(Customer,stored.customer_id)
        assert obj(cust.address_json)['city']=='Boston'


def test_shape_outline_has_no_personal_values():
    payload={'platform_order_id':'10001',
             'address':{'address1':'SECRET STREET','city':'SECRET CITY'},
             'line_items':[{'sku':'PRIVATE-SKU','fulfiller':{'name':'Dreamship'},
                            'variant':{'sku':'PRIVATE-SKU'},
                            'print_areas':[{'url':'https://secret.example/file'}]}]}
    shape=teeinblue._schema_outline(payload)
    assert 'address' in shape['order']
    assert 'fulfiller' in shape['first_line']
    assert 'name' in shape['line_fulfillment']
    assert 'sku' in shape['line_variant']
    for sensitive in ('SECRET STREET','SECRET CITY','PRIVATE-SKU','https://secret.example'):
        assert sensitive not in str(shape)


def test_integrations_displays_cron_status_without_web_teeinblue_key(auth):
    import json
    from app.models import State
    with SessionLocal.begin() as db:
        db.add(State(key='teeinblue_last_sync',value=json.dumps({
           'status':'ok','checked':10,'matched':9,'design_items':11,
           'addresses_seen':8,'timestamp':'2026-11-23T00:00:00Z'})))
    client, _ = auth
    response=client.get('/integrations')
    assert response.status_code==200
    assert 'Seller API connected (cron)' in response.text
    assert '11 items with print files' in response.text
    assert '8 addresses received' in response.text


def test_tracking_from_seller_updates_each_line_and_blocks_duplicate_dispatch(auth):
    from app.models import Activity, TeeinblueFulfillment
    from app.ingestion import obj
    client, _ = auth
    oid = _insert()
    with SessionLocal.begin() as db:
        db.add(Item(order_id=oid, shopify_id='gid://shopify/LineItem/12',
                    title='Second synthetic item', sku='SYNTHETIC-SECOND', quantity=1))
    data = {
        'platform_order_id': '10001',
        'platform_domain': 'warmistry-test.myshopify.com',
        'tib_status': '13', 'fulfillment_status': 'partial',
        'line_items': [
            {'id': 11, 'platform_sku': 'ORN-PET-01', 'sku': 'SUPPLIER-ONLY',
             'fulfiller': 'Printway', 'status': '9', 'is_fulfilled': True,
             'tracking_number': 'SYNTHETIC-TRACK', 'shipment_carrier': 'Mock carrier',
             'tracking_url': 'https://tracking.example.invalid/synthetic'},
            {'id': 12, 'platform_sku': 'SYNTHETIC-SECOND', 'fulfiller': 'Dreamship',
             'status': '8'},
        ],
    }
    with patch.object(teeinblue, 'settings', _settings()):
        result = teeinblue.merge_order(data, oid)
        assert result['fulfillment_updated'] and result['tracking_lines'] == 1
        assert not teeinblue.merge_order(data, oid)['fulfillment_updated']
        stale = {**data, 'tib_status': 'ready', 'fulfillment_status': 'unfulfilled',
                 'line_items': [{**data['line_items'][0], 'status': 'ready',
                     'is_fulfilled': False, 'tracking_number': '', 'tracking_url': ''},
                     data['line_items'][1]]}
        assert not teeinblue.merge_order(stale, oid)['fulfillment_updated']
    with SessionLocal() as db:
        evidence = db.get(TeeinblueFulfillment, oid)
        lines = obj(evidence.lines_json)
        assert evidence.status == 'partial' and evidence.blocks_dispatch
        assert lines['tib:11']['status'] == 'fulfilled'
        assert lines['tib:11']['tracking']['SYNTHETIC-TRACK']['carrier'] == 'Mock carrier'
        assert lines['tib:12']['status'] == 'sent' and not lines['tib:12']['tracking']
        assert not db.scalars(select(Job)).all()
        assert len(db.scalars(select(Activity).where(Activity.event == 'fulfillment_sync')).all()) == 1
    queue = client.get('/orders?stage=sent').text
    assert '>Sent</span>' in queue and '1 of 2 lines shipped' in queue
    assert 'SYNTHETIC-TRACK' in client.get(f'/orders/{oid}').text
    check = client.get(f'/orders/{oid}/preflight/printway').json()
    assert not check['ok'] and any('Teeinblue reports' in e for e in check['errors'])


def test_unknown_order_cannot_receive_tracking_and_no_tracking_is_invented():
    from app.models import TeeinblueFulfillment
    from app.ingestion import obj
    oid = _insert()
    data = {'platform_order_id': '99999', 'tib_status': 10}
    with patch.object(teeinblue, 'settings', _settings()):
        assert teeinblue.merge_order(data, oid)['status'] == 'unmatched_seller_order'
        assert teeinblue.merge_order({**data, 'platform_order_id': '10001'}, oid)['tracking_lines'] == 0
    with SessionLocal() as db:
        record = db.get(TeeinblueFulfillment, oid)
        assert record.status == 'sent' and record.blocks_dispatch
        assert not obj(record.lines_json)


def test_historical_fulfillment_sync_leaves_existing_design_and_address_intact():
    oid = _insert()
    before = {}
    with SessionLocal() as db:
        order = db.get(Order, oid)
        before = {'shipping':order.shipping_json, 'designs':order.items[0].designs_json}
    incoming = _seller_doc()
    document = incoming['data']['order']
    document['tib_status'] = '10'
    document['shipping_address']['address1'] = 'Different synthetic street'
    with patch.object(teeinblue, 'settings', _settings()):
        result = teeinblue.sync_teeinblue(max_orders=25, client=HTTP(value=incoming), initial_backfill=True)
    assert result['scan_complete'] and result['fulfillment_updated'] == 1
    with SessionLocal() as db:
        order = db.get(Order, oid)
        assert order.shipping_json == before['shipping']
        assert order.items[0].designs_json == before['designs']
        assert order.teeinblue_fulfillment.status == 'sent'


def test_bulk_tracking_scan_uses_cursor_and_exact_shopify_id():
    oid = _insert()
    calls = []

    def respond(request):
        calls.append(str(request.url))
        assert request.method == 'GET' and request.url.path == '/openapi/v1/orders'
        assert request.url.params['platform'] == 'shopify'
        if 'cursor' not in request.url.params:
            return httpx.Response(200, json={
                'data':[{'platform_order_id':'99999','tib_status':'12'}],
                'meta':{'next_cursor':'opaque-next'},
            })
        assert request.url.params['cursor'] == 'opaque-next'
        return httpx.Response(200, json={
            'data':[{'platform_order_id':'10001','platform_domain':'warmistry-test.myshopify.com',
                     'tib_status':'12','line_items':[{'id':11,'status':'9',
                     'tracking_number':'MOCK-TRACK'}]}],
            'meta':{'next_cursor':None},
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as stub, patch.object(teeinblue, 'settings', _settings()):
        report = teeinblue.backfill_teeinblue_fulfillment(client=stub)
    assert report['scan_complete'] and report['matched'] == report['tracking_lines'] == 1
    assert len(calls) == 2
    with SessionLocal() as db:
        assert db.get(Order, oid).teeinblue_fulfillment.status == 'fulfilled'
        assert db.scalar(select(Job)) is None


def test_detail_scan_fills_lines_for_summary_only_orders():
    oid = _insert()
    summary = {'platform_order_id':'10001','tib_status':'12'}
    detail = {**summary, 'line_items':[{'id':11, 'status':'9',
        'tracking_number':'MOCK-TRACK', 'shipment_carrier':'Mock carrier'}]}
    with patch.object(teeinblue, 'settings', _settings()):
        teeinblue.merge_order(summary, oid, fulfillment_only=True)
        stub = HTTP(value=detail)
        found = teeinblue.sync_teeinblue(max_orders=5, client=stub,
            initial_backfill=True, missing_lines_only=True)
        second = teeinblue.sync_teeinblue(max_orders=5, client=stub,
            initial_backfill=True, missing_lines_only=True)
    assert found['tracking_lines'] == 1 and found['scan_complete']
    assert second['checked'] == 0 and second['scan_complete']
    assert len(stub.calls) == 1


def test_missing_design_sync_prioritizes_new_orders_without_skipping_tracking():
    from app.models import State

    ids = []
    with SessionLocal.begin() as db:
        for n in range(6):
            raw = fixture_order()
            raw['id'] = 'gid://shopify/Order/' + str(10001+n)
            line = raw['lineItems']['nodes'][0]
            line['id'] += str(n)
            if n >= 4:
                line['customAttributes'] = []
            order = record_order(db,raw)
            ids.append(order.id)

    batches = []
    def respond(request):
        number = request.url.path.rsplit('/',1)[-1]
        assert request.method == 'GET'
        batches[-1].append(number)
        if number == '10006':
            return httpx.Response(404)
        data = _seller_doc()
        data['data']['order']['shopify_order_id'] = number
        return httpx.Response(200,json=data)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http, patch.object(teeinblue,'settings',_settings()):
        for _ in range(2):
            batches.append([])
            result = teeinblue.sync_teeinblue(max_orders=3,client=http)
        assert result['priority_design_items_recovered'] == 1
        assert batches == [['10006','10001','10002'],['10005','10003','10004']]
    with SessionLocal() as db:
        assert db.get(State,'teeinblue_fulfillment_cursor').value == str(ids[3])
        assert 'final.png' in db.get(Order,ids[4]).items[0].designs_json
        assert not db.get(Order,ids[4]).items[0].reviewed
        assert db.get(Order,ids[5]).items[0].designs_json == '[]'
        assert db.scalar(select(Job)) is None


def test_duplicate_sku_pairs_teeinblue_art_by_unique_customization_not_position():
    from app.airtable import _preview_customization
    from app.ingestion import obj
    from copy import deepcopy

    a = '11111111-2222-3333-4444-555555555555'
    b = '22222222-2222-3333-4444-555555555555'
    def preview(uid):
        return {'url':'https://example.test/temporary-preview','filename':uid+'.jpg'}
    assert _preview_customization([preview(a), preview(b)]) == ''
    assert _preview_customization([{'filename':'image.png'}]) == ''
    raw = fixture_order()
    lines = raw['lineItems']['nodes']
    lines.append(deepcopy(lines[0]))
    lines[1]['id'] += '2'
    for line, uid in zip(lines, (a, b)):
        line['customAttributes'] = [{'key':'Airtable Image Preview','value':preview(uid)['url'],
                                     'customization_uuid':_preview_customization(preview(uid))}]
    with SessionLocal.begin() as db:
        order_id = record_order(db, raw, 'airtable').id
    def remote(uid):
        return {'platform_sku':lines[0]['sku'], 'print_areas':[{'key':'front',
                'customization_uuid':uid,'url':'https://cdn.teeinblue.com/designs/'+uid+'.png'}]}
    with patch.object(teeinblue, 'settings', _settings()):
        duplicate = teeinblue.merge_order({'platform_order_id':'10001', 'line_items':[remote(a),remote(a)]},order_id)
        assert duplicate['items'] == 0
        merged = teeinblue.merge_order({'platform_order_id':'10001', 'line_items':[remote(b),remote(a)]}, order_id)
    assert merged['recovered_design_items'] == 2
    with SessionLocal() as db:
        order = db.get(Order, order_id)
        for item, uid in zip(order.items,(a,b)):
            assert obj(item.designs_json)[0]['url'].endswith(uid+'.png')
            assert not item.reviewed


def test_unmatched_artwork_is_visible_on_its_order_and_never_attached_to_a_line(auth):
    from copy import deepcopy

    raw = fixture_order()
    raw['lineItems']['nodes'][0]['customAttributes'] = []
    other = deepcopy(raw['lineItems']['nodes'][0])
    other['id'] += '2'
    raw['lineItems']['nodes'].append(other)
    with SessionLocal.begin() as db:
        oid = record_order(db,raw).id
    files = ['https://cdn.teeinblue.com/prints/mock-one.png','https://cdn.teeinblue.com/prints/mock-two.png']
    doc = {'platform_order_id':'10001', 'line_items':[
        {'id':n,'platform_sku':other['sku'],'print_areas':[{'key':'front','url':url}]}
        for n,url in enumerate(files,300)]}
    with patch.object(teeinblue,'settings',_settings()):
        assert teeinblue.merge_order(doc,oid)['items'] == 0
    page = auth[0].get(f'/orders/{oid}')
    assert page.status_code == 200
    assert 'Teeinblue files awaiting line item matching' in page.text
    assert all(f'src="{url}"' in page.text for url in files)
    with SessionLocal() as db:
        assert all(item.designs_json=='[]' and not item.reviewed for item in db.get(Order,oid).items)
        assert db.scalar(select(Job)) is None

def test_recipient_phone_survives_shopify_refresh_for_same_address_only():
    from app.ingestion import shipping_phone
    oid = _insert()
    with patch.object(teeinblue,'settings',_settings()):
        teeinblue.merge_order(_seller_doc(),oid)
    raw = fixture_order()
    raw['shippingAddress']['phone'] = None
    raw['phone'] = '+1 202-555-0190'
    with SessionLocal.begin() as db:
        order = record_order(db,raw)
        assert shipping_phone(obj(order.shipping_json)) == '+1 202-555-0108'
        raw['shippingAddress'].update(name='Gift Recipient',address1='Another street')
        record_order(db,raw)
        assert shipping_phone(obj(order.shipping_json)) == '+1 202-555-0190'
    with patch.object(teeinblue,'settings',_settings()):
        teeinblue.merge_order(_seller_doc(),oid)
    with SessionLocal() as db:
        assert shipping_phone(obj(db.get(Order,oid).shipping_json)) == '+1 202-555-0190'


def test_dreamship_acceptance_and_shipping_are_distinct_across_syncs(auth):
    from app.models import TeeinblueFulfillment
    from app.order_status import fulfillment
    from app.dashboard_sales import dashboard_sales
    from app import providers
    from app.tracking import drawer_shipments
    from app.ingestion import j

    oid = _insert()
    line = {'id': 123, 'platform_sku': 'ORN-PET-01', 'status': 8, 'is_fulfilled': True,
            'fulfiller': {'fulfillment_linked_id': '54321'}}
    doc = {'platform_order_id': '10001', 'tib_status': 10, 'line_items': [line]}
    with SessionLocal.begin() as db:
        order = db.get(Order, oid)
        item = order.items[0]
        item.provider = item.provider_hint = 'dreamship'
        name = order.name
        # This is the representation persisted by older releases.
        order.teeinblue_fulfillment = TeeinblueFulfillment(status='sent', blocks_dispatch=True,
            lines_json=j({'tib:123': {'item_id':item.id, 'status':'fulfilled', 'tracking':{}}}))
        assert fulfillment(order).key == 'sent'

    raw = {'id':54321, 'reference_id':name, 'status':'accepted', 'test_order':False,
           'fulfillments':[{'expected_ship_by_date':'2026-12-03'}]}
    received = []
    def report(request):
        assert request.method == 'GET' and request.url.path == '/v1/orders/54321/'
        received.append(request.url.path)
        return httpx.Response(200, json=raw)

    with httpx.Client(transport=httpx.MockTransport(report)) as http, \
         patch.object(teeinblue, 'settings', replace(_settings(), dreamship_token='fixture')), \
         patch.object(providers, 'settings', replace(providers.settings, dreamship_token='fixture')):
        def refresh():
            teeinblue.sync_seller_document(doc, oid, http, fulfillment_only=True)
            with SessionLocal() as db:
                o = db.get(Order, oid)
                entry = obj(o.teeinblue_fulfillment.lines_json)['tib:123']
                assert o.teeinblue_fulfillment.blocks_dispatch and not o.jobs
                return fulfillment(o), entry, drawer_shipments(o)
        raw.update(reference_id='wrong-order')
        state, entry, parcels = refresh()
        assert entry['status'] == 'sent' and 'dreamship_receipt' not in entry and not parcels
        raw.update(reference_id=name, test_order=True)
        assert 'dreamship_receipt' not in refresh()[1]
        raw['test_order'] = False
        state, entry, parcels = refresh()
        assert state.key == 'sent' and not state.detail and not parcels
        client, _ = auth
        page = client.get(f'/orders/{oid}')
        assert page.status_code == 200 and '>Sent<' in page.text
        assert 'Accepted by Dreamship' not in page.text
        assert name in client.get('/orders?stage=sent').text
        assert name not in client.get('/orders?stage=shipped').text
        raw['fulfillments'] = [{'tracking_number':'12345678','status':'pre_transit'}]
        state, _, parcels = refresh()
        assert state.key == 'sent' and parcels[0]['sources'] == ['Dreamship']
        doc['tib_status'] = 12
        assert refresh()[0].key == 'sent'
        with SessionLocal() as db:
            assert dashboard_sales(db, 'all')['workload']['Dreamship'] == 1
        raw['fulfillments'][0]['status'] = 'transit'
        state, _, parcels = refresh()
        assert state.key == 'shipped' and parcels[0]['number'] == '12345678'
        with SessionLocal() as db:
            assert dashboard_sales(db, 'all')['workload']['Dreamship'] == 0
        raw['status'] = 'fulfilled'
        raw['fulfillments'][0]['status'] = 'delivered'
        assert refresh()[0].key == 'delivered'
        raw.update(status='accepted', fulfillments=[])
        assert refresh()[0].key == 'delivered'
        assert len(received) == 8


def test_historical_dreamship_reference_also_requires_matching_parcel():
    from app import providers
    from app.models import AirtableShipment
    from app.order_status import fulfillment
    from app.tracking import drawer_shipments

    oid = _insert()
    with SessionLocal.begin() as db:
        o = db.get(Order, oid)
        o.items[0].provider_hint = 'dreamship'
        name = o.name
        o.airtable_shipment = AirtableShipment(status='fulfilled', numbers=['0012345'])
    doc = {'platform_order_id':'10001', 'tib_status':10, 'line_items':[
        {'id':123, 'platform_sku':'ORN-PET-01', 'status':8, 'is_fulfilled':True}]}
    rows = [{'id':54321, 'reference_id':name}, {'id':67890, 'reference_id':name}]
    parcel = {'tracking_number':'some-other-parcel', 'status':'transit'}

    def report(request):
        assert request.method == 'GET'
        if request.url.path == '/v1/orders/':
            return httpx.Response(200, json={'data':[r for r in rows if r['reference_id'] == request.url.params['reference_id']]})
        assert request.url.path == '/v1/orders/54321/'
        return httpx.Response(200, json={**rows[0], 'status':'fulfilled', 'fulfillments':[parcel]})

    def refresh(http):
        teeinblue.sync_seller_document(doc, oid, http, fulfillment_only=True)
        with SessionLocal() as db:
            o = db.get(Order, oid)
            return fulfillment(o).key, [p['number'] for p in drawer_shipments(o)]
    with httpx.Client(transport=httpx.MockTransport(report)) as http, \
         patch.object(teeinblue, 'settings', replace(_settings(), dreamship_token='fixture')), \
         patch.object(providers, 'settings', replace(providers.settings, dreamship_token='fixture')):
        assert refresh(http) == ('sent', [])
        rows.pop()
        assert refresh(http) == ('sent', [])
        parcel['tracking_number'] = '0012345'
        assert refresh(http) == ('shipped', ['0012345'])
        parcel['status'] = 'delivered'
        assert refresh(http) == ('delivered', ['0012345'])
