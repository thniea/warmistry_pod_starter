import json

from app.db import SessionLocal
from app.ingestion import record_order
from app.models import Job, TeeinblueFulfillment
from app.tracking import usps_label
from .test_ingestion import fixture_order


def test_usps_label_recognizes_carrier_and_historical_links():
    label = '0000000000000000000001'
    for url in (
        f'https://tools.usps.com/go/TrackConfirmAction?tLabels={label}',
        f'https://tools.usps.com/tracking/?tLabels={label}',
        f'https://tools.usps.com/tracking/{label}',
    ):
        assert usps_label({'url': url}) == label
    assert usps_label({'carrier': 'U.S.P.S.', 'number': 'ec 000-000-001 us'}) == 'EC000000001US'
    assert usps_label({'carrier': 'USPS Ground Advantage', 'number': label}) == label
    assert usps_label({'carrier': 'USPS', 'number': label,
                       'url': 'https://tools.usps.com/tracking/1111111111'}) == label
    assert usps_label({'carrier': 'USPS', 'number': 'pending'}) == ''
    assert usps_label({'url': 'https://tools.usps.com/tracking/?tLabels=000000001&tLabels=000000002'}) == ''
    assert usps_label({'number': label}) is None
    assert usps_label({'url': f'https://tools.usps.com.example.invalid/tracking/{label}'}) is None
    assert usps_label({'carrier': 'UPS', 'url': f'https://tools.usps.com/tracking/{label}'}) is None


def test_existing_order_renders_usps_for_both_sources_and_keeps_other_carrier_link(auth):
    client, _ = auth
    label = '9400000000000000000000'
    old_url = f'https://tools.usps.com/go/TrackConfirmAction?tLabels={label}'
    other_url = 'https://tracking.example.invalid/other'
    with SessionLocal.begin() as db:
        order = record_order(db, fixture_order())
        oid = order.id
        lines = {'tib:10': {'status': 'fulfilled', 'sku': 'ORN-PET-01',
                             'tracking': {label: {'number': label, 'carrier': 'usps', 'url': old_url}}}}
        lines['tib:10']['provider'] = 'dreamship'
        duplicate = {**lines['tib:10'], 'sku': 'SECOND-LINE'}
        db.add(TeeinblueFulfillment(order_id=oid, status='fulfilled', lines_json=json.dumps(lines)))
        db.add(Job(order_id=oid, provider='dreamship', status='shipped', external_ref='TEST-SHIP',
                   tracking_json=json.dumps([
                       {'carrier': 'USPS', 'number': 'EC000000001US', 'status': 'In transit'},
                       {'carrier': 'Other', 'number': 'TEST-OTHER', 'url': other_url}])))
    response = client.get(f'/orders/{oid}')
    assert response.status_code == 200
    html = response.text
    assert old_url not in html
    for code in (label, 'EC000000001US'):
        assert f'href="https://tools.usps.com/tracking/{code}"' in html
        assert f'<code>{code}</code>' in html
    assert html.count('class="usps-tracking"') == 2
    assert 'Status from Teeinblue · Fulfilled' in html
    assert 'Status from Dreamship · In transit' in html
    assert f'href="{other_url}"' in html
    assert 'https://www.usps.com/manage/' in html
    with SessionLocal.begin() as db:
        lines['tib:11'] = duplicate
        db.get(TeeinblueFulfillment, oid).lines_json = json.dumps(lines)
    drawer = client.get(f'/orders/{oid}?preview=true')
    assert drawer.status_code == 200
    assert drawer.text.count('class="drawer-parcel"') == 3
    assert drawer.text.count(f'href="https://tools.usps.com/tracking/{label}"') == 1
    assert 'Teeinblue · Dreamship' in drawer.text and 'In transit' in drawer.text
    assert f'href="{other_url}"' in drawer.text and 'Copy tracking number' in drawer.text
    assert 'No tracking number yet.' not in drawer.text
    with SessionLocal() as db:
        assert old_url in db.get(TeeinblueFulfillment, oid).lines_json
