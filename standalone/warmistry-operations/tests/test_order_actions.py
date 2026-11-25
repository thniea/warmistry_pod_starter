import io
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import httpx
from PIL import Image
import pytest
from sqlalchemy import func, select
from app import dispatch_sources, order_actions
from app.config import settings
from app.db import SessionLocal
from app.models import Activity, Item, Job, Order
from .test_workflow import prepare, FakeProvider


def action_form(browser, oid):
    page = browser.get(f'/orders/{oid}').text
    url = re.search(r'data-action-checks="([^"]+)"', page)[1]
    response = browser.get(url)
    assert response.status_code == 200
    data = {k: re.search(r'name="'+k+r'" value="([^"]+)"',response.text)[1] for k in ('version','csrf','proof')}
    return response.text, {**data, 'confirm':'yes'}


def pending():
    oid, iid = prepare()
    with SessionLocal.begin() as db:
        item = db.get(Item, iid)
        item.reviewed, item.review_signature, item.reviewed_by = False, '', None
    return oid, iid


def test_one_confirmation_audits_and_only_sends_once(auth, automatic_checks, monkeypatch):
    browser, _ = auth
    oid, iid = pending()
    api = FakeProvider()
    monkeypatch.setattr('app.workflows.adapter', lambda *args: api)
    html, form = action_form(browser, oid)
    assert html.count('type="checkbox"') == 1 and 'Approve &amp; send' in html.replace(' & ', ' &amp; ')
    assert 'data-blocked="no"' in html
    browser.post(f'/orders/{oid}/decision',data={**form, 'confirm':''})
    assert api.calls == 0
    with SessionLocal() as db:
        prior_id = db.scalar(select(func.max(Activity.id))) or 0
    barrier = Barrier(2)
    def submit(_):
        barrier.wait()
        return browser.post(f'/orders/{oid}/decision', data=form, follow_redirects=False).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(submit, range(2))) == [303, 303]
    assert api.calls == 1
    with SessionLocal() as db:
        assert db.get(Item,iid).reviewed
        events = db.scalars(select(Activity).where(Activity.order_id==oid, Activity.id>prior_id)).all()
        for event in ('design_checked','review','dispatch_requested','dispatched'):
            assert len([r for r in events if r.event == event and r.actor == '1' and r.created_at]) == 1
    page = browser.get(f'/orders/{oid}').text
    assert 'View tracking' in page and 'data-action-checks=' not in page


def test_warning_changed_image_duplicate_and_failed_lookup(auth, automatic_checks, monkeypatch):
    browser, _ = auth
    oid, iid = pending()
    api = FakeProvider()
    monkeypatch.setattr('app.workflows.adapter', lambda *args: api)
    url = f'/orders/{oid}/decision'
    for size, dpi, state in [((500,300), 300, 'error'), ((600,300), 150, 'warning')]:
        image = io.BytesIO()
        Image.new('RGB', size).save(image,format='PNG',dpi=(dpi,dpi))
        automatic_checks['image'] = image.getvalue()
        html, data = action_form(browser, oid)
        assert f'check-{state}' in html
        browser.post(url, data=data)
        assert api.calls == 0
    data['reason'] = 'Reviewed the original at full size.'
    automatic_checks['error'] = 'Duplicate or unavailable'
    browser.post(url, data=data)
    assert api.calls == 0
    automatic_checks['error'] = ''
    with SessionLocal.begin() as db:
        item = db.get(Item,iid)
        item.quantity += 1
    browser.post(url, data=data)
    assert api.calls == 0
    _, fresh = action_form(browser, oid)
    browser.post(url, data={**fresh,'reason':data['reason']})
    assert api.calls == 1
    with SessionLocal() as db:
        assert db.scalar(select(Activity.detail).where(Activity.event=='print_warning_accepted')) == data['reason']


def test_real_lookup_contracts(monkeypatch):
    oid,_ = pending()
    fake = replace(settings,dreamship_token='mock',printway_token='mock',teeinblue_api_key='mock',
                   teeinblue_order_url_template='https://api.teeinblue.com/v1/orders/{order_id}',
                   shopify_admin_api_access_token='mock')
    for module in ('providers','teeinblue','shopify','dispatch_sources'):
        monkeypatch.setattr('app.'+module+'.settings',fake)
    condition = {'source':''}
    def handle(req):
        host = req.url.host
        if host.endswith('myshopify.com'):
            assert req.method == 'POST' and b'mutation' not in req.content
            data = {'data':{'order':{'id':'gid://shopify/Order/10001','name':'#10001',
                    'displayFinancialStatus':'PAID','displayFulfillmentStatus':'UNFULFILLED',
                    'fulfillments':[{'id':'a'}] if condition['source']=='Shopify' else []}}}
        elif host=='api.teeinblue.com':
            assert req.method == 'GET'
            data={'data':{'shopify_order_id':'10001','tib_status':6,'items':[{'shopify_line_item_id':'11',
                  'status':8 if condition['source']=='Teeinblue' else 2}]}}
        elif host=='apis.printway.io':
            assert req.method == 'GET'
            assert req.url.path.endswith('/order/detail')
            rows=[{'order_name':'#10001','pw_order_id':'PW42'}] if condition['source']=='Printway' else []
            data={'success':True,'data':rows}
            if condition['source']=='wrong-ref':
                data['data']=[{'order_name':'other','pw_order_id':'PW42'}]
            if condition['source']=='route-missing':
                return httpx.Response(404,json={})
        else:
            assert req.method == 'GET' and host=='api.dreamship.com' and req.url.params['reference_id'] in ('#10001','10001')
            rows=[{'reference_id':'10001'}] if condition['source']=='Dreamship' else []
            data={'paging':{'count':len(rows),'next':None,'previous':None},'data':rows}
            if condition['source']=='incomplete':
                data['paging']['count']=1
            if condition['source']=='offline':
                return httpx.Response(503,json={})
        return httpx.Response(200,json=data)
    with SessionLocal() as db, httpx.Client(transport=httpx.MockTransport(handle)) as http:
        for source in ('','Shopify','Teeinblue','Printway','Dreamship','offline','wrong-ref','route-missing','incomplete'):
            condition['source'] = source
            results = dict(dispatch_sources.reconcile_sources(db.get(Order, oid), ['printway','dreamship'], http))
            failure = {'offline':'Dreamship', 'incomplete':'Dreamship', 'route-missing':'Printway',
                       'wrong-ref':'Printway'}.get(source, source)
            assert {name for name, error in results.items() if error} == ({failure} if failure else set())


def test_split_order_claims_both_groups_before_any_create(auth, automatic_checks, monkeypatch):
    from app.ingestion import record_order
    from app.models import Mapping, DirectSku
    from .test_ingestion import fixture_order
    browser, _ = auth
    fake = replace(settings, provider_test_mode=False, printway_token='mock',dreamship_token='mock')
    monkeypatch.setenv('ENABLE_LIVE_DISPATCH','true')
    monkeypatch.setattr('app.dispatch_policy.settings',fake)
    raw = fixture_order()
    raw['lineItems']['nodes'].append(dict(raw['lineItems']['nodes'][0],id='gid://shopify/LineItem/22',sku='second'))
    with SessionLocal.begin() as db:
        for sku,p in [('ORN-PET-01','dreamship'),('second','printway')]:
            db.add(Mapping(sku=sku,provider=p,variant_id='42',printarea_key='front'))
            db.add(DirectSku(shopify_sku=sku,provider=p,provider_variant_id='42',fulfilled_sku='42',
                             maker_location='US',printarea_keys_json='["front"]',confirmed=True))
        oid = record_order(db,raw).id
    created=[]
    class Supplier:
        def __init__(self, provider):
            self.provider = provider
        def prepare_create(self, ref, order, items, **kwargs):
            assert len(items) == 1 and items[0].provider == self.provider
            return (ref,)
        def send_create(self, ref):
            with SessionLocal() as db:
                assert len(db.scalars(select(Job).where(Job.order_id==oid)).all()) == 2
            created.append(self.provider)
            return self.provider+'-42'
    monkeypatch.setattr('app.workflows.adapter',lambda provider,client:Supplier(provider))
    _, form = action_form(browser,oid)
    browser.post(f'/orders/{oid}/decision',data=form)
    assert sorted(created) == ['dreamship','printway']
    browser.post(f'/orders/{oid}/decision',data=form)
    assert len(created) == 2


def test_separate_approver_cannot_submit_their_own_live_approval(auth, automatic_checks, monkeypatch):
    from app.dispatch_policy import KEY
    from app.models import State
    browser,_ = auth
    oid,_ = pending()
    api=FakeProvider()
    monkeypatch.setattr('app.workflows.adapter',lambda *args:api)
    monkeypatch.setenv('ENABLE_LIVE_DISPATCH','true')
    monkeypatch.setattr('app.dispatch_policy.settings',replace(settings,provider_test_mode=False))
    with SessionLocal.begin() as db:
        db.add(State(key=KEY,value='{"mode":"live","separate_approver":true}'))
    html, form = action_form(browser,oid)
    assert 'Approve print files' in html
    response=browser.post(f'/orders/{oid}/decision',data=form)
    assert 'Waiting for an authorized sender.' in response.text and 'data-action-checks=' not in response.text
    browser.post(f'/orders/{oid}/decision',data=form)
    assert not api.calls
    with SessionLocal() as db:
        assert db.scalar(select(Job)) is None


def test_airtable_mode_checks_current_order_without_shopify(monkeypatch):
    from app import airtable
    from .test_airtable import SCHEMA
    oid, _ = pending()
    config = replace(settings, order_source='airtable', airtable_token='mock', airtable_base_id='appTest',
                     teeinblue_api_key='mock', teeinblue_order_url_template='https://api.teeinblue.com/orders/{order_id}',
                     dreamship_token='mock', shopify_client_id='', shopify_client_secret='')
    for module in (airtable, dispatch_sources, dispatch_sources.tib):
        monkeypatch.setattr(module, 'settings', config)
    monkeypatch.setattr('app.providers.settings', config)
    state = dict(mode='ok')
    visited = []
    def handle(req):
        assert req.method == 'GET'
        host = req.url.host
        visited.append(host)
        if host == 'api.teeinblue.com':
            payload = {'data':{'shopify_order_id':'10001','tib_status':6,
                               'items':[{'shopify_line_item_id':'11','status':2}]}}
        elif host == 'api.dreamship.com':
            payload = {'paging':{'count':0,'next':None},'data':[]}
        elif host == 'api.airtable.com':
            if '/meta/' in req.url.path:
                extra = ('Fulfillment Status','Tracking Number','Shipment Status','Shipped At','Total Refunded','Cancelled')
                table = dict(SCHEMA[0], fields=SCHEMA[0]['fields'] + [{'name': col} for col in extra])
                payload = {'tables': [table]}
            else:
                assert '10001' in req.url.params['filterByFormula']
                assert 'Customer Email' not in req.url.params.get_list('fields[]')
                assert req.url.params['maxRecords'] == '2'
                fields={'Order ID':'10001','Order Number':'#10001','Payment Status':'paid','Fulfillment Status':'unfulfilled'}
                mode=state['mode']
                if isinstance(mode,tuple):
                    fields[mode[0]]=mode[1]
                records=[{'id':'rec1','fields':fields}]
                if mode == 'duplicate':
                    records *= 2
                if mode == 'not found':
                    records = []
                if mode == 'offline':
                    return httpx.Response(503)
                payload = {'records':records}
        else:
            pytest.fail('Unexpected network request to ' + host)
        return httpx.Response(200,json=payload)
    modes=['ok','duplicate','not found','offline',('Order ID','10002'),('Order Number','different'),
           ('Payment Status','refunded'),('Cancelled',True),('Total Refunded',1),('Total Refunded','unknown'),
           ('Fulfillment Status','fulfilled'),('Fulfillment Status',''),('Tracking Number','TRACK'),
           ('Shipped At','2026-11-25'),('Shipment Status','shipped')]
    with SessionLocal() as db, httpx.Client(transport=httpx.MockTransport(handle)) as http:
        for mode in modes:
            state['mode']=mode
            visited.clear()
            result=dict(dispatch_sources.reconcile_sources(db.get(Order, oid), ['dreamship'], http))
            assert set(result)=={'Airtable','Teeinblue','Dreamship'}
            assert {k for k,v in result.items() if v} == (set() if mode == 'ok' else {'Airtable'}), (mode,result)
            assert set(visited) == {'api.airtable.com','api.teeinblue.com','api.dreamship.com'}
