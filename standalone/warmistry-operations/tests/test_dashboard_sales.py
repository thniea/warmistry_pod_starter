import json
from datetime import date

import httpx
from sqlalchemy import select

from app import airtable
from app.dashboard_sales import CATALOG, dashboard_sales, date_range, refresh_catalog, shop_date
from app.db import SessionLocal
from app.ingestion import record_order
from app.models import Item, Job, Order, OrderSales, State, TeeinblueFulfillment
from .test_ingestion import fixture_order
from .test_airtable import SCHEMA, ORDER, ITEM


def test_airtable_orders_use_purchase_date_and_product_identity():
    schema = [dict(table, fields=list(table['fields'])) for table in SCHEMA]
    schema[1]['fields'].append({'id': 'prod', 'name': 'Product ID'})
    schema[0]['fields'].append({'id': 'updated', 'name': 'Updated At'})
    maps = {kind: airtable._columns(kind, table) for kind, table in airtable._tables(schema).items()}
    raw_order = {**ORDER, 'fields': {**ORDER['fields'], 'Updated At': '2026-11-24T18:00:00Z'}}
    raw_line = {**ITEM, 'fields': {**ITEM['fields'], 'Product ID': ['123'], 'Quantity': 4}}
    rows, _ = airtable.build_orders([raw_order], [raw_line], maps=maps)
    with SessionLocal.begin() as db:
        order = record_order(db, rows[0], source='airtable')
        record_order(db, rows[0], source='airtable')
        facts = db.get(OrderSales, order.id)
        assert facts.sale_day == date(2026, 11, 21)
        assert json.loads(facts.sold_items)[0][::3] == ['123', 4]
        assert dashboard_sales(db, today=date(2026,11,22))['cards']['yesterday']['value'] == '29.95 USD'


def test_dashboard_filter_units_multiple_currencies_and_order_values(auth):
    client, _ = auth
    today = date(2026, 11, 24)
    with SessionLocal.begin() as db:
        db.add(State(key=CATALOG, value=json.dumps({'products': {'12': ['Published product', 'published']}})))
        for n, stamp, qty, status, currency in (
            (1,'2026-11-24T07:59:00Z',2,'PAID','USD'),
            (2,'2026-11-24T08:00:00Z',3,'PAID','USD'),
            (3,'2026-11-24T10:00:00Z',40,'REFUNDED','CAD'),
            (4,'2026-10-31T18:00:00Z',9,'PAID','USD'),
        ):
            raw = fixture_order()
            raw.update(id=str(n), createdAt=stamp, displayFinancialStatus=status)
            raw['currentTotalPriceSet']['shopMoney']['currencyCode'] = currency
            line = raw['lineItems']['nodes'][0]
            line.update(id='line'+str(n), product_id='12', currentQuantity=qty, sku='sku'+str(n))
            record_order(db, raw)
        report = dashboard_sales(db, today=today)
        assert report['cards']['today'] == {'count': 2, 'value': '24.99 CAD · 24.99 USD', 'missing': 0}
        assert report['cards']['yesterday']['count'] == 1
        assert report['products'] == [{'title':'Published product', 'units':5, 'image':'',
                                       'url':'https://warmistry.com/products/published'}]
        assert dashboard_sales(db, 'last_month', today)['products'][0]['units'] == 9
        assert dashboard_sales(db, 'today', today)['products'][0]['units'] == 3
    html = client.get('/?period=all').text
    assert 'Top 5 best sellers' in html and 'Orders in the last 14 days' in html and 'Recent activity' not in html
    assert 'https://warmistry.com/products/published' in html
    assert html.count('Total value') == 3
    assert html.count('Los Angeles time') == 1
    assert 'Orders today' not in html and 'Orders yesterday' not in html
    assert len(report['days']) == 14
    assert report['days'][0] == {'day': date(2026,11,11), 'count': 0}
    assert [d['count'] for d in report['days']] == [0] * 12 + [1, 2]
    assert report['workload'] == {'Printway': 0, 'Dreamship': 0}


def test_calendar_dst_boundaries_and_previous_year():
    assert shop_date('2026-07-01T07:00:00Z') == date(2026,7,1)
    assert shop_date('2026-07-01T06:59:59Z') == date(2026,6,30)
    assert shop_date('2026-11-01') == date(2026,11,1)
    assert date_range('last_month', date(2027,1,1)) == (date(2026,12,1),date(2027,1,1))


def test_storefront_refresh_uses_all_pages_and_keeps_only_published_products():
    def page(req):
        after = json.loads(req.content)['variables']['after']
        i = 2 if after else 1
        return httpx.Response(200, json={'data': {'products': {
            'nodes': [{'id':f'gid://shopify/Product/{i}','title':'Same title','handle':f'gift-{i}',
                       'onlineStoreUrl':f'https://warmistry.com/products/gift-{i}'}],
            'pageInfo': {'hasNextPage': not after,'endCursor': str(i)}}}})
    with httpx.Client(transport=httpx.MockTransport(page)) as http, SessionLocal.begin() as db:
        refresh_catalog(db, http)
        assert set(json.loads(db.scalar(select(State.value).where(State.key==CATALOG)))['products']) == {'1','2'}


def test_top_five_storefront_images_and_chart_boundaries(auth):
    client, _ = auth
    with SessionLocal.begin() as db:
        products = {str(i): [f'Gift {i}', f'gift-{i}'] for i in range(1, 7)}
        db.add(State(key=CATALOG, value=json.dumps({
            'products': products, 'campaigns': {'601': '6'},
            'images': {'6': 'https://cdn.shopify.com/img/product6.jpg'},
        })))
        for i, stamp in enumerate(('2026-11-01', '2026-11-02', '2026-11-15', '2026-11-16')):
            order = Order(shopify_id=str(i), name=f'W{i}')
            db.add(order)
            db.flush()
            sold = [[str(n), f'Gift {n}', '', n] for n in range(1, 6)]
            sold.append(['', 'Old title', '4nv_601_7', 6])
            db.add(OrderSales(order_id=order.id, sale_day=date.fromisoformat(stamp), sold_items=json.dumps(sold)))
        report = dashboard_sales(db, today=date(2026, 11, 15))
        assert [day['count'] for day in report['days']] == [1] + [0] * 12 + [1]
        assert [row['units'] for row in report['products']] == [18, 15, 12, 9, 6]
        best = report['products'][0]
        assert best['title'] == 'Gift 6' and best['url'].endswith('/products/gift-6')
        assert best['image'].endswith('/product6.jpg')
    html = client.get('/?period=all').text
    assert 'src="https://cdn.shopify.com/img/product6.jpg"' in html
    assert html.count('class="seller-rank"') == 5 and '↗' not in html


def test_current_provider_load_counts_split_orders_and_excludes_dispatched_history():
    with SessionLocal.begin() as db:
        for i, (order_state, job_state, providers) in enumerate([
            ('UNFULFILLED', 'production', [('printway', 'sent'), ('printway', 'sent'), ('dreamship', 'sending')]),
            ('UNFULFILLED', 'delivered', [('printway', 'sent'), ('dreamship', 'ready')]),
            ('FULFILLED', 'production', [('printway', 'sent')]),
            ('UNFULFILLED', None, [('dreamship', 'sent'), ('printify', 'sent')]),
            ('UNFULFILLED', None, [('dreamship', 'fulfilled')]),
        ]):
            order = Order(shopify_id=str(i), name=f'W{i}', fulfillment=order_state)
            db.add(order)
            db.flush()
            lines = {str(n): {'provider': p, 'status': s} for n, (p, s) in enumerate(providers)}
            db.add(TeeinblueFulfillment(order_id=order.id, status='partially_sent',
                                        blocks_dispatch=True, lines_json=json.dumps(lines)))
            if job_state:
                db.add(Job(order_id=order.id, provider='printway', status=job_state, external_ref=f'R{i}'))
        report = dashboard_sales(db)
        assert report['workload'] == {'Printway': 1, 'Dreamship': 2}
        assert report['cards']['active']['count'] == 2


def test_historical_teeinblue_rows_use_the_matching_item_and_completed_lines_leave_production():
    with SessionLocal.begin() as db:
        orders = [Order(shopify_id=str(i), name=f'W{i}') for i in range(4)]
        db.add_all(orders)
        db.flush()
        items = [Item(shopify_id=f'L{i}', order_id=o.id, provider='printway') for i, o in enumerate(orders)]
        db.add_all(items)
        db.flush()
        for i, order in enumerate(orders):
            line = {'provider': '', 'item_id': items[i].id, 'status': 'sent'}
            if i == 1:
                line['status'] = 'fulfilled'
            if i == 2:
                line['item_id'] = items[0].id  # Incorrect cross-order link.
            if i == 3:
                items[i].provider_hint = 'printify'
            db.add(TeeinblueFulfillment(order_id=order.id, status='sent', blocks_dispatch=True,
                                        lines_json=json.dumps({'l': line})))
            db.add(OrderSales(order_id=order.id, amount=12))
        report = dashboard_sales(db)
        assert report['workload'] == {'Printway': 1, 'Dreamship': 0}
        assert report['cards']['active'] == {'count': 1, 'value': '12.00 USD', 'missing': 0}
