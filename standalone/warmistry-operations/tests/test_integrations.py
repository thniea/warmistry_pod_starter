"""Read-only Shopify connection check never imports orders or creates production jobs."""
from unittest.mock import patch
from app.db import SessionLocal
from app.models import Order, Job
from sqlalchemy import select

class FakeHttp:
    closed = False
    def close(self):
        self.closed = True

class FakeShopify:
    def __init__(self):
        self.http = FakeHttp()
        self.queries = []
    def graph(self, query):
        self.queries.append(query)
        if 'shop {' in query:
            return {'shop': {'name':'Warmistry Test','myshopifyDomain':'warmistry-test.myshopify.com'}}
        if 'orders(' in query:
            return {'orders': {'nodes': []}}
        if 'customers(' in query:
            return {'customers': {'nodes': []}}
        raise ValueError('Unexpected GraphQL query')

def test_read_only_preflight(auth):
    client, _ = auth
    import re
    csrf = re.search(r'name="csrf" value="([^"]+)"',client.get('/integrations').text).group(1)
    fake = FakeShopify()
    with patch('app.main.Shopify', return_value=fake):
        r = client.post('/integrations/check-shopify',data={'csrf':csrf},follow_redirects=False)
    assert r.status_code == 303
    assert r.headers['location'].startswith('/integrations?')
    assert len(fake.queries) == 3
    assert fake.http.closed
    with SessionLocal() as db:
        assert db.scalar(select(Order)) is None
        assert db.scalar(select(Job)) is None

def test_read_only_preflight_requires_csrf(auth):
    client, _ = auth
    fake = FakeShopify()
    with patch('app.main.Shopify', return_value=fake):
        r = client.post('/integrations/check-shopify',data={},follow_redirects=False)
    assert r.status_code == 403
    assert not fake.queries

def test_read_only_preflight_rejects_wrong_shop(auth):
    client, _ = auth
    import re
    csrf = re.search(r'name="csrf" value="([^"]+)"',client.get('/integrations').text).group(1)
    fake = FakeShopify()
    fake.graph = lambda query: {'shop':{'myshopifyDomain':'unexpected.myshopify.com'}}
    with patch('app.main.Shopify', return_value=fake):
        r = client.post('/integrations/check-shopify',data={'csrf':csrf},follow_redirects=False)
    assert r.status_code == 303
    from urllib.parse import unquote
    assert 'connection check failed' in unquote(r.headers['location'])
    assert fake.http.closed


def test_airtable_mode_disables_direct_shopify_access(auth,monkeypatch):
    from app import main
    from dataclasses import replace
    from urllib.parse import unquote
    import re
    client,_=auth
    monkeypatch.setattr(main,'settings',replace(main.settings,order_source='airtable',scheduler_key='test-scheduler'))
    with patch('app.main.Shopify',side_effect=AssertionError('Shopify must remain offline')):
        page = client.get('/integrations').text
        assert '/integrations/check-shopify' not in page
        csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
        response=client.post('/integrations/check-shopify',data={'csrf':csrf},follow_redirects=False)
        assert response.status_code==303
        assert 'disabled' in unquote(response.headers['location'])
    with patch('app.main.sync_orders',side_effect=AssertionError('Unexpected Shopify sync')), \
         patch('app.main.sync_airtable',return_value={'orders':2}) as sync, \
         patch('app.main.poll_tracking',return_value={}):
        response=client.post('/internal/sync',headers={'X-Scheduler-Key':'test-scheduler'})
        assert response.json()=={'orders':2,'errors':[],'shipments':{}}
        sync.assert_called_once()


def test_connection_sections_and_tracking_in_progress(auth):
    import json
    from app.models import State
    client, _ = auth
    with SessionLocal.begin() as db:
        db.add(State(key='supplier_tracking_web_poll',value=json.dumps({
            'status':'polling','providers':['printify'],'worker_tick':'2026-11-29T01:20:00Z'})))
    sources = client.get('/integrations')
    assert sources.status_code == 200 and 'id="mode-live"' not in sources.text
    providers = client.get('/integrations?section=providers').text
    for action in ('check-catalog/printway','check-catalog/dreamship','check-printify','check-merchize'):
        assert f'action="/integrations/{action}"' in providers
    tracking = client.get('/integrations?section=tracking').text
    assert 'In progress' in tracking and '28/11/2026 17:20 PST' in tracking
    assert 'No run recorded' in tracking and 'Provider orders checked</dt>' not in tracking
    assert 'id="mode-live"' in client.get('/integrations?section=dispatch').text


def test_catalog_checks_are_read_only_and_preserve_context(auth):
    from app.provider_catalog_browser import CatalogError
    client, _ = auth
    import re
    from urllib.parse import unquote
    csrf = re.search(r'name="csrf" value="([^"]+)"',client.get('/integrations').text)[1]
    for name in ('printway','dreamship'):
        with patch('app.provider_catalog_browser.browse',return_value={'items':[{'id':'1'}]}) as browse:
            route = '/integrations/check-catalog/'+name
            assert client.post(route,data={}).status_code == 403
            assert not browse.called
            response = client.post(route,data={'csrf':csrf},follow_redirects=False)
            assert response.status_code==303 and response.headers['location'].startswith('/integrations?section=providers&')
            assert 'verified' in unquote(response.headers['location'])
            browse.assert_called_once_with(name,limit=1)
        with patch('app.provider_catalog_browser.browse',side_effect=CatalogError('HTTP 403')):
            response = client.post(route,data={'csrf':csrf})
            assert response.status_code==200 and 'catalog check failed' in response.text
    assert client.post('/integrations/check-catalog/other',data={'csrf':csrf}).status_code==404
    with SessionLocal() as db:
        assert db.scalar(select(Job)) is None and db.scalar(select(Order)) is None
