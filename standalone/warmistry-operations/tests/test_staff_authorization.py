"""Exercise the team workflow through the same forms, permissions and cookies used by staff."""
from contextlib import ExitStack
from html.parser import HTMLParser
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import SessionLocal
from app.ingestion import record_order
from app.main import app, ph
from app.models import Activity, Item, Job, User
from .test_ingestion import fixture_order


PASSWORD = 'TeamFixture#Only2026'
DEVICE = 'Warmistry test browser'


class FormInputs(HTMLParser):
    """Read a rendered form, including disabled and unchecked matrix checkboxes."""

    def __init__(self, html, action=None):
        super().__init__()
        self.action = action
        self.inside = False
        self.values = {}
        self.checked = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == 'form':
            self.inside = self.action is None or attr.get('action') == self.action
        if tag != 'input' or not self.inside or 'disabled' in attr:
            return
        if name := attr.get('name'):
            if attr.get('type') == 'checkbox':
                if 'checked' in attr:
                    self.checked.append((name, attr.get('value', 'on')))
            else:
                self.values[name] = attr.get('value', '')

    def handle_endtag(self, tag):
        if tag == 'form':
            self.inside = False


def csrf(browser, path):
    response = browser.get(path, follow_redirects=False)
    assert response.status_code == 200
    return FormInputs(response.text).values['csrf']


def login(browser, email, password=PASSWORD):
    token = csrf(browser, '/login')
    return browser.post('/login', data={'email': email, 'password': password, 'csrf': token},
                        follow_redirects=False)


@pytest.fixture
def browser_factory():
    with ExitStack() as stack:
        def new_browser(device=DEVICE):
            browser = TestClient(app, headers={'User-Agent': device})
            stack.callback(browser.close)
            return browser
        yield new_browser


def existing_member(role):
    with SessionLocal.begin() as db:
        user = User(name='Team member', email=f'{role}@example.test', role=role,
                    password_hash=ph.hash(PASSWORD))
        db.add(user)
        db.flush()
        return user.id, user.email


def example_order():
    raw = fixture_order()
    raw['customer']['defaultPhoneNumber'] = {'phoneNumber': '+12025550138'}
    raw['shippingAddress']['phone'] = '+12025550138'
    with SessionLocal.begin() as db:
        order = record_order(db, raw)
        return order.id, order.items[0].id, order.customer_id


@pytest.mark.parametrize('role', ['viewer', 'designer', 'reviewer', 'staff'])
def test_role_boundaries_on_real_order_routes(browser_factory, role, monkeypatch):
    # All four roles are outside the default dispatch boundary, including existing staff.
    _, email = existing_member(role)
    oid, iid, _ = example_order()
    browser = browser_factory()
    assert login(browser, email).status_code == 303
    token = csrf(browser, '/orders')
    path = f'/orders/{oid}'
    line = f'{path}/items/{iid}'
    monkeypatch.setattr('app.workflows.adapter',
                        lambda *a, **kw: pytest.fail('An unauthorized request reached a provider adapter'))
    for route in ('/staff', '/integrations', '/activity'):
        assert browser.get(route, follow_redirects=False).status_code == 403, route
    forbidden = [
        (path + '/release', {'provider': 'dreamship', 'source_checked': 'yes', 'expected_mode': 'test'}),
        (line + '/assign', {'provider': 'printway'}),
        ('/mappings', {'sku': 'TEST-ONLY', 'provider': 'dreamship'}),
        ('/integrations/dispatch-policy', {'mode': 'test'}),
    ]
    if role in ('viewer', 'designer'):
        forbidden += [
            (line + '/review', {'confirm': 'yes'}),
            (line + '/design-check', {'confirm': 'yes', 'design_key': 'old'}),
            (line + '/provider-proposal', {'provider': 'printway', 'reason': 'Fixture reason'}),
            (path + '/note', {'note': 'Restricted note'}),
        ]
    else:
        response = browser.post(path + '/note', data={'csrf': token, 'note': 'Review this layout'},
                                follow_redirects=False)
        assert response.status_code == 303
        with SessionLocal() as db:
            assert db.scalar(select(Activity.id).where(Activity.order_id == oid, Activity.event == 'order_note'))
    for route, fields in forbidden:
        response = browser.post(route, data={'csrf': token, **fields}, follow_redirects=False)
        assert response.status_code == 403, route
    with SessionLocal() as db:
        assert db.scalar(select(func.count(Job.id))) == 0
        assert not db.get(Item, iid).reviewed


def test_viewer_contacts_are_private_in_templates_and_search(browser_factory):
    _, email = existing_member('viewer')
    oid, _, cid = example_order()
    browser = browser_factory()
    assert login(browser, email).status_code == 303
    for route in ('/orders', f'/orders/{oid}', f'/orders/{oid}?preview=true',
                  '/customers', f'/customers/{cid}'):
        response = browser.get(route, follow_redirects=False)
        assert response.status_code == 200, route
        for contact in ('anna@example.com', '2025550138', '202-555-0138', '(202) 555-0138'):
            assert contact not in response.text, (route, contact)
    assert browser.get('/customers/export.csv', follow_redirects=False).status_code == 403
    for route in ('/orders', '/customers'):
        response = browser.get(route, params={'q': 'anna@example.com'})
        assert 'Anna Smith' not in response.text, route
        assert browser.get(route, params={'q': 'Anna Smith'}).status_code == 200


def test_saved_matrix_applies_to_active_sessions_and_preserves_locked_roles(auth, browser_factory):
    admin, _ = auth
    _, email = existing_member('reviewer')
    oid, _, _ = example_order()
    member = browser_factory()
    assert login(member, email).status_code == 303
    token = csrf(member, '/orders')
    note_path = f'/orders/{oid}/note'
    assert member.post(note_path, data={'csrf': token, 'note': 'Before update'},
                       follow_redirects=False).status_code == 303

    matrix_path = '/staff/matrix'
    fields = FormInputs(admin.get('/staff').text, matrix_path)
    assert ('grant', 'reviewer:notes') in fields.checked
    assert ('grant', 'viewer:dispatch_live') not in fields.checked
    selected = [(name, value) for name, value in fields.checked if value != 'reviewer:notes']
    payload = [('csrf', fields.values['csrf']), ('version', fields.values['version']), *selected]
    response = admin.post(matrix_path, content=urlencode(payload),
                          headers={'Content-Type': 'application/x-www-form-urlencoded'},
                          follow_redirects=False)
    assert response.status_code == 303
    assert member.post(note_path, data={'csrf': token, 'note': 'After update'},
                       follow_redirects=False).status_code == 403
    assert member.get('/orders', follow_redirects=False).status_code == 200
    with SessionLocal() as db:
        details = db.scalars(select(Activity.detail).where(Activity.order_id == oid,
                                                            Activity.event == 'order_note')).all()
        assert 'Before update' in details and 'After update' not in details


def test_account_lifecycle_preserves_history_and_revokes_sessions(auth, browser_factory):
    admin, _ = auth
    target, email = existing_member('viewer')
    token = csrf(admin, '/staff')
    first, second = browser_factory('QA desktop'), browser_factory('QA tablet')
    assert login(first, email).status_code == 303
    assert login(second, email).status_code == 303
    profile = f'/staff/{target}'

    def change(action, **fields):
        return admin.post(f'{profile}/{action}', data={'csrf': token, **fields}, follow_redirects=False)

    page = admin.get(profile)
    assert page.status_code == 200 and email in page.text
    for device in ('QA desktop', 'QA tablet'):
        assert device in page.text
    assert first.get(profile + '/activity.csv', follow_redirects=False).status_code == 403
    report = admin.get(profile + '/activity.csv')
    assert report.status_code == 200 and 'text/csv' in report.headers['content-type']
    assert change('signout').status_code == 303
    for browser in (first, second):
        assert browser.get('/orders', follow_redirects=False).status_code in (303, 401)
    assert login(first, email).status_code == 303
    assert change('suspend').status_code == 303
    assert first.get('/orders', follow_redirects=False).status_code in (303, 401)
    assert login(second, email).status_code == 401
    assert change('activate').status_code == 303
    assert login(second, email).status_code == 303
    assert change('reset', password='UpdatedFixture#2026').status_code == 303
    assert second.get('/orders', follow_redirects=False).status_code in (303, 401)
    assert login(second, email).status_code == 401
    assert login(second, email, 'UpdatedFixture#2026').status_code == 303
    assert change('revoke').status_code == 400
    assert second.get('/orders', follow_redirects=False).status_code == 200
    assert change('revoke', confirm='revoke').status_code == 303
    assert second.get('/orders', follow_redirects=False).status_code in (303, 401)
    assert login(second, email, 'UpdatedFixture#2026').status_code == 401
    assert admin.get(profile).status_code == 200
    with SessionLocal() as db:
        assert db.get(User, target).active is False


def test_duplicate_email_and_only_active_admin_are_protected(auth):
    admin, _ = auth
    token = csrf(admin, '/staff')
    form = {'csrf': token, 'name': 'Sample viewer', 'email': 'viewer@example.test',
            'password': PASSWORD, 'role': 'viewer'}
    assert admin.post('/staff', data=form, follow_redirects=False).status_code == 303
    admin.post('/staff', data={**form, 'email': 'VIEWER@EXAMPLE.TEST'}, follow_redirects=False)
    with SessionLocal() as db:
        users = db.scalars(select(User)).all()
        assert len(users) == 2
        target = next(u for u in users if u.role == 'admin')
        owner_id = target.id
    for action, data in [('role', {'role': 'viewer'}), ('suspend', {}), ('revoke', {'confirm': 'revoke'})]:
        admin.post(f'/staff/{owner_id}/{action}', data={'csrf': token, **data}, follow_redirects=False)
        with SessionLocal() as db:
            owner = db.get(User, owner_id)
            assert owner.active and owner.role == 'admin'
        assert admin.get('/staff', follow_redirects=False).status_code == 200


def test_designer_can_replace_a_print_file_and_reviewer_only_proposes_provider(browser_factory, monkeypatch):
    from app.models import ArtworkOverride
    from .test_artwork_gallery import image_bytes

    for key in ('ARTWORK_S3_BUCKET', 'ARTWORK_S3_ENDPOINT_URL', 'ARTWORK_S3_ACCESS_KEY_ID',
                'ARTWORK_S3_SECRET_ACCESS_KEY'):
        monkeypatch.delenv(key, raising=False)
    designer_id, designer_email = existing_member('designer')
    _, reviewer_email = existing_member('reviewer')
    oid, iid, _ = example_order()
    with SessionLocal.begin() as db:
        item = db.get(Item, iid)
        item.designs_json = '[{"key":"front","url":"https://cdn.example.test/original.png"}]'
        item.provider = item.provider_hint = 'dreamship'
    designer, reviewer = browser_factory(), browser_factory()
    assert login(designer, designer_email).status_code == 303
    assert login(reviewer, reviewer_email).status_code == 303
    line = f'/orders/{oid}/items/{iid}'
    png = ('sample.png', image_bytes(), 'image/png')
    for member, status in ((reviewer, 403), (designer, 303)):
        response = member.post(line + '/artwork-upload', data={'area': 'front', 'csrf': csrf(member, '/orders')},
                               files={'artwork': png}, follow_redirects=False)
        assert response.status_code == status
    response = reviewer.post(line + '/provider-proposal', data={'provider': 'printway',
                             'reason': 'Alternative production route', 'csrf': csrf(reviewer, '/orders')},
                             follow_redirects=False)
    assert response.status_code == 303
    with SessionLocal() as db:
        item = db.get(Item, iid)
        replacement = db.scalar(select(ArtworkOverride).where(ArtworkOverride.item_id == iid))
        assert replacement and replacement.created_by == designer_id
        assert item.provider == 'dreamship' and not item.reviewed
        assert db.scalar(select(func.count(Job.id))) == 0


def test_operations_manager_can_review_activity_but_cannot_administer_staff(auth, browser_factory):
    admin, _ = auth
    target, email = existing_member('operations')
    _, _, cid = example_order()
    browser = browser_factory()
    assert login(browser, email).status_code == 303
    for path in ('/', '/activity', '/mappings', f'/customers/{cid}'):
        assert browser.get(path, follow_redirects=False).status_code == 200, path
    assert 'anna@example.com' in browser.get(f'/customers/{cid}').text
    for path in ('/staff', '/integrations', '/customers/export.csv'):
        assert browser.get(path, follow_redirects=False).status_code == 403, path
    response = admin.post(f'/staff/{target}/role', data={'csrf': csrf(admin, '/staff'), 'role': 'viewer'},
                          follow_redirects=False)
    assert response.status_code == 303
    assert browser.get('/orders', follow_redirects=False).status_code in (303, 401)
    assert login(browser, email).status_code == 303
    assert browser.get('/activity', follow_redirects=False).status_code == 403
    assert 'anna@example.com' not in browser.get(f'/customers/{cid}').text


def test_returning_an_approved_file_requires_another_design_check(auth):
    from app.ingestion import review_form_signature
    from app.models import Activity, Item
    from app.order_detail import checked_keys
    from .test_workflow import prepare

    browser, _ = auth
    order_id, item_id = prepare()
    key = f'{item_id} verified-test-design'
    with SessionLocal.begin() as db:
        version = review_form_signature(db.get(Item, item_id))
        db.add(Activity(actor='1',event='design_checked',order_id=order_id,detail=key))
    route = f'/orders/{order_id}/items/{item_id}/return-for-review'
    form = {'csrf':csrf(browser, f'/orders/{order_id}'), 'reason':'Correct the crop', 'version':version}
    assert browser.post(route, data=form, follow_redirects=False).status_code == 303
    assert browser.post(route, data=form, follow_redirects=False).status_code == 409
    with SessionLocal() as db:
        assert not db.get(Item, item_id).reviewed
        assert key not in checked_keys(db, order_id)
        assert db.scalar(select(Activity).where(Activity.event == 'approval_rework', Activity.order_id == order_id))


def test_admin_customer_export_is_audited(auth):
    from app.models import Activity

    browser, _ = auth
    example_order()
    response = browser.get('/customers/export.csv')
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/csv')
    assert 'anna@example.com' in response.text
    with SessionLocal() as db:
        assert db.scalar(select(Activity).where(Activity.event == 'customer_export'))
