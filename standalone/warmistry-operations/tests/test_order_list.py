import json
from datetime import datetime, timedelta, timezone

from app.dashboard_sales import CATALOG
from app.db import SessionLocal
from app.ingestion import record_order
from app.models import Job, OrderListSource, State
from app.order_list import listing, wait_badge
from .test_ingestion import fixture_order


def test_queue_age_thresholds_include_exactly_thirty_minutes():
    now = datetime(2026, 11, 24, 14, tzinfo=timezone.utc)
    for age, color in [(899, 'green'), (900, 'yellow'), (1800, 'yellow'), (1801, 'red')]:
        assert wait_badge(now - timedelta(seconds=age), now)['color'] == color
    assert wait_badge(now - timedelta(minutes=135), now)['label'] == 'Waiting 2h 15m'
    assert wait_badge(None, now) is None


def test_badges_follow_filters_count_orders_once_and_use_source_timestamp(auth):
    client, _ = auth
    thumbnail = 'https://cdn.shopify.com/example/thumb.jpg'
    with SessionLocal.begin() as db:
        db.add(State(key=CATALOG, value=json.dumps({
            'products': {'512': ['New catalog name', 'new-name']}, 'images': {'512':thumbnail}})))
        for index in range(3):
            raw = fixture_order()
            raw.update(id='ord'+str(index), name='#ORDER'+str(index), note='Gift note')
            line = raw['lineItems']['nodes'][0]
            line.update(id='line'+str(index), product_id='512', sku='SKU-DETAIL-ONLY')
            if not index:
                raw['lineItems']['nodes'].append({**line, 'id':'second'})
            order = record_order(db, raw)
            for item in order.items:
                item.provider_hint = 'dreamship' if index != 2 else 'printway'
                item.provider = item.provider_hint
            if index == 1:
                db.add(Job(order_id=order.id, provider='dreamship', status='shipped',
                           external_ref='MOCK', needs_attention=True))
            if not index:
                first, customer_id = order.id, order.customer_id
        db.flush()
        report = listing(db, 'ORDER', '', 'dreamship', '', 1)
        assert report['counts'] == {'':2,'ready':0,'sent':0,'shipped':1,'delivered':0,'canceled':0,'attention':2}
        by_name = {r['order'].name:r for r in report['rows']}
        assert by_name['#ORDER0']['waiting'] and not by_name['#ORDER1']['waiting']
        assert by_name['#ORDER0']['time']['start'] == int(datetime.fromisoformat(raw['createdAt']).timestamp())
        assert by_name['#ORDER0']['image'] == thumbnail
        report = listing(db, '', '', 'dreamship', 'fulfilled', 1)
        assert report['count'] == 1 and report['rows'][0]['order'].name == '#ORDER1'
        assert 'provider=dreamship' in report['list_url'](status='released')
    html = client.get('/orders', params={'q':'#ORDER0','provider':'dreamship'}).text
    assert thumbnail in html and 'SKU-DETAIL-ONLY' not in html
    assert 'Customer note' in html and '+1</span>' in html
    assert '<small class="order-placed">20/11/2026 18:00 PST</small>' in html.split('#ORDER0</a>')[1].split('</td>')[0]
    result = client.get(f'/orders/{first}?preview=true')
    assert 'No tracking number yet.' in result.text
    assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
    assert 'data-order-preview' in result.text and 'SKU-DETAIL-ONLY' in result.text
    assert 'Gift note' in result.text and 'Dreamship' in result.text and 'Open file' in result.text
    assert thumbnail in result.text and 'data-wait-start=' in result.text
    assert 'Boston, MA 02101' in result.text and f'/customers/{customer_id}' in result.text
    profile = client.get(f'/customers/{customer_id}')
    assert profile.status_code == 200 and '#ORDER0' in profile.text
    assert 'artwork-upload' not in result.text and '/release' not in result.text


def test_date_only_cannot_start_wait_clock_and_stale_report_does_not_reset_it():
    with SessionLocal.begin() as db:
        raw = fixture_order()
        raw['createdAt'] = '2026-11-21'
        order = record_order(db, raw)
        assert db.get(OrderListSource, order.id).placed_at is None
        row = listing(db, '', '', '', '', 1)['rows'][0]
        assert row['placed'] == '21/11/2026' and row['time'] is None
        raw['source_created_at'] = '2026-11-21T20:30:00-08:00'
        record_order(db, raw)
        saved = db.get(OrderListSource, order.id).placed_at
        assert saved is not None and saved.day == 22
        raw['source_created_at'] = ''
        record_order(db, raw)
        assert db.get(OrderListSource, order.id).placed_at == saved
