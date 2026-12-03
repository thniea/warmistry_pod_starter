import os,tempfile,secrets
from argon2 import PasswordHasher
DB_FILE=tempfile.NamedTemporaryFile(prefix='wmops-test-',suffix='.db',delete=False).name
os.environ.update({'DATABASE_URL':'sqlite:///'+DB_FILE,'ENVIRONMENT':'development',
                   'SESSION_SECRET':'test-session-secret-'*5,
                   'ADMIN_EMAIL':'owner@example.com',
                   'ADMIN_PASSWORD_HASH':PasswordHasher().hash('VerySecurePassword#2026'),
                   'SHOPIFY_SHOP_DOMAIN':'warmistry-test.myshopify.com',
                   'SHOPIFY_WEBHOOK_SECRET':'test-shopify-signing-secret',
                   'DREAMSHIP_WEBHOOK_SECRET':'test-dreamship-signing-secret',
                   'PRINTIFY_API_TOKEN':'only-test-token','PRINTIFY_SHOP_ID':'1234',
                   'PROVIDER_TEST_MODE':'true'})
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.db import Base,engine,SessionLocal

@pytest.fixture(autouse=True)
def reset_db():
    Base.metadata.drop_all(bind=engine);Base.metadata.create_all(bind=engine)
    from app.models import User
    from app.main import ph
    with SessionLocal.begin() as db:
        db.add(User(email='owner@example.com',name='Owner',password_hash=ph.hash('VerySecurePassword#2026'),role='admin'))

@pytest.fixture
def client():
    with TestClient(app) as c:yield c

@pytest.fixture
def auth(client):
    login=client.get('/login');assert login.status_code==200
    import re
    token=re.search(r'name="csrf" value="([^"]+)"',login.text).group(1)
    r=client.post('/login',data={'csrf':token,'email':'owner@example.com','password':'VerySecurePassword#2026'},follow_redirects=False)
    assert r.status_code==303
    return client,token


@pytest.fixture
def automatic_checks(monkeypatch):
    """Synthetic files and independent read-only source results; no external I/O."""
    from dataclasses import replace
    import io
    from PIL import Image
    from app import order_actions
    from app.config import settings
    monkeypatch.setattr('app.direct_fulfillment.settings', replace(settings, dreamship_token='fixture', printway_token='fixture'))
    monkeypatch.setattr(order_actions, 'source_for', lambda routes, sku: {'print_areas': [[1, 'front', 'Front', 600, 300, 300]]})
    image = io.BytesIO()
    Image.new('RGB', (600, 300)).save(image, format='PNG', dpi=(300,300))
    data = {'image': image.getvalue(), 'error': ''}
    monkeypatch.setattr(order_actions, 'source_bytes', lambda url, http: data['image'])
    monkeypatch.setattr(order_actions, 'reconcile_sources', lambda order, providers, http:
                        [(name, data['error'] if name == 'Shopify' else '') for name in ('Shopify', 'Teeinblue', *providers)])
    return data
