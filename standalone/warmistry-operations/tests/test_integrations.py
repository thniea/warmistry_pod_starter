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
