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
            line.update(id='line'+str(n), product_id='12', currentQuantity=qty, sku='sku'+str(n),unit_price='7.99')
            record_order(db, raw)
        report = dashboard_sales(db, today=today)
        assert report['cards']['today'] == {'count': 2, 'value': '24.99 CAD · 24.99 USD', 'missing': 0}
        assert report['cards']['yesterday']['count'] == 1
        assert report['products'] == [{'title':'Published product', 'units':5, 'image':'', 'revenue':[{'value':'39.95 USD','previous':None,'change':None}],
                                       'url':'https://warmistry.com/products/published'}]
        assert dashboard_sales(db, 'last_month', today)['products'][0]['units'] == 9
        assert dashboard_sales(db, 'today', today)['products'][0]['units'] == 3
    html = client.get('/?period=all').text
    assert 'Top 5 best sellers' in html and 'Orders over time' in html and 'Recent activity' not in html
    assert 'https://warmistry.com/products/published' in html
    assert html.count('Total value') == 3
    assert html.count('Los Angeles time') == 1
    assert 'Orders today' not in html and 'Orders yesterday' not in html
    assert len(report['days']) == 24
    assert report['days'][0]['day'] == date(2026,11,1)
    assert [d['count'] for d in report['days']] == [0] * 22 + [1, 2]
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
        assert [day['count'] for day in report['days']] == [1, 1] + [0] * 12 + [1]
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
        report = dashboard_sales(db, 'all')
        # The last Dreamship line has only a Teeinblue fulfillment flag.
        assert report['workload'] == {'Printway': 1, 'Dreamship': 3, 'Printify': 1}
        assert report['cards']['sent']['count'] == 5

        test_order = Order(shopify_id='test-job', name='TEST')
        db.add(test_order)
        db.flush()
        db.add(Job(order_id=test_order.id, provider='dreamship', status='production',
                   external_ref='TEST', submitted_snapshot='{"test_order": true}'))
        assert dashboard_sales(db, 'all')['workload'] == report['workload']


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
        report = dashboard_sales(db, 'all')
        assert report['workload'] == {'Printway': 1, 'Dreamship': 0, 'Printify': 1}
        assert report['cards']['sent'] == {'count': 3, 'value': '36.00 USD', 'missing': 0}


def test_whole_dashboard_filters_current_state_by_purchase_date_and_keeps_links_scoped(auth):
    client, _ = auth
    with SessionLocal.begin() as db:
        for group, day, provider in [('IN', date(2026, 10, 31), 'printway'),
                                     ('OUT', date(2026, 11, 1), 'dreamship'),
                                     ('UNDATED', None, 'dreamship')]:
            for kind in ('review', 'flagged', 'active'):
                code = group + '-' + kind
                order = Order(shopify_id=code, name=code, payment='PAID', currency='USD')
                db.add(order)
                db.flush()
                db.add(OrderSales(order_id=order.id, sale_day=day, amount=10,
                                  sold_items=json.dumps([['', group+' product', code, 1]])))
                db.add(Item(shopify_id=code, order_id=order.id, sku=code, provider=provider))
                if kind != 'review':
                    db.add(Job(order_id=order.id, provider=provider, external_ref=code,
                               needs_attention=kind == 'flagged', status='attention' if kind == 'flagged' else 'production'))
        report = dashboard_sales(db, 'last_month', date(2026, 11, 25))
        assert report['cards']['total'] == {'count': 3, 'value': '30.00 USD', 'missing': 0}
        assert report['cards']['ready']['count'] == 0
        assert report['cards']['attention']['count'] == 2
        assert report['cards']['sent']['count'] == 1
        assert 'today' not in report['cards'] and 'yesterday' not in report['cards']
        assert report['queue'].lines == report['queue'].missing_files == 1
        assert report['workload'] == {'Printway': 1, 'Dreamship': 0}
        assert [row['name'] for row in report['work_queue']] == ['IN-review', 'IN-flagged']
        assert all(row['issue'] for row in report['work_queue'])
        assert [p['title'] for p in report['products']] == ['IN product']
        assert sum(b['count'] for b in report['days']) == 3
        all_time = dashboard_sales(db, 'all')
        assert all_time['cards']['total']['count'] == 9
        assert all_time['undated'] == 3
        assert sum(b['count'] for b in all_time['days']) == 6
    bounds = 'start=2026-10-31&end=2026-10-31'
    html = client.get('/?period=custom&'+bounds).text
    assert html.count('<select name="period"') == 1 and 'Oct 31, 2026' in html
    assert '/orders?start=2026-10-31&amp;end=2026-10-31&amp;status=ready' in html
    assert 'OUT-' not in html and 'UNDATED-' not in html
    listing = client.get('/orders?'+bounds+'&status=attention').text
    assert 'IN-review' in listing and 'OUT-review' not in listing and 'UNDATED-review' not in listing
    assert 'Showing 2 of 2 orders' in listing and 'Clear date filter' in listing
    assert client.get('/?period=custom&start=2026-11-05&end=2026-11-01').status_code == 422
    incomplete = client.get('/?period=custom&end=2026-11-01')
    assert incomplete.status_code == 422 and 'Choose both' in incomplete.text
    assert 'sales-card"' not in incomplete.text


def test_chart_covers_full_selected_window_including_empty_and_long_ranges():
    with SessionLocal.begin() as db:
        for index, day in enumerate([date(2023, 12, 31), date(2024, 1, 1), date(2026, 2, 1)]):
            order = Order(shopify_id=str(index), name=str(index))
            db.add(order)
            db.flush()
            db.add(OrderSales(order_id=order.id, sale_day=day, amount=5))
        for start, end, unit, count in [
                ('2025-01-01', '2025-01-01', 'Day', 0),
                ('2023-12-21', '2024-02-05', '7-day interval', 2),
                ('2023-10-15', '2024-04-12', 'Month', 2),
                ('2023-12-31', '2026-01-01', 'Year', 2)]:
            sales = dashboard_sales(db, 'custom', start=start, end=end)
            bars = sales['days']
            assert sales['chart_unit'] == unit
            assert bars[0]['day'].isoformat() == start and bars[-1]['end'].isoformat() == end
            assert all((b['day'] - a['end']).days == 1 for a, b in zip(bars, bars[1:]))
            assert sum(b['count'] for b in bars) == sales['cards']['total']['count'] == count
        days = dashboard_sales(db, '14days', date(2024, 1, 1))['days']
        assert len(days) == 14 and days[0]['day'] == date(2023, 12, 19)


def test_work_queue_prioritizes_flags_then_oldest_ready_order(monkeypatch):
    from app.order_status import Status

    statuses = {}
    with SessionLocal.begin() as db:
        for n, stage in enumerate(['ready', 'sent', 'ready', 'shipped', 'ready', 'ready', 'ready', 'ready', 'delivered']):
            order = Order(shopify_id=str(n), name=f'W{n}')
            db.add(order)
            db.flush()
            db.add(OrderSales(order_id=order.id, sale_day=date(2026, 11, 20 - n)))
            statuses[order.id] = Status(stage, 'Check shipment' if n == 1 else '')
        monkeypatch.setattr('app.order_status.status_index', lambda *args: statuses)
        queue = dashboard_sales(db, 'all')['work_queue']
        assert [row['name'] for row in queue] == ['W1', 'W7', 'W6', 'W5', 'W4', 'W2']
        assert [row['issue'] for row in queue] == ['Check shipment'] + [''] * 5


def test_comparable_dates_percent_changes_and_all_time():
    from app.dashboard_sales import change, order_period, previous_period
    for key, day, expected in [
        ('month', date(2026,11,28), (date(2026,10,1),date(2026,10,28))),
        ('month', date(2026,3,30), (date(2026,2,1),date(2026,2,28))),
        ('last_month', date(2024,4,2), (date(2024,2,1),date(2024,2,29))),
        ('week', date(2026,11,1), (date(2026,10,19),date(2026,10,25))),
        ('custom', date(2026,11,1), (date(2025,12,29),date(2025,12,31))),
    ]:
        prev = previous_period(order_period(key,day,'2026-01-01','2026-01-03'))
        assert (prev.first,prev.last) == expected
    assert previous_period(order_period('all',date.today())) is None
    assert change(14,22) == {'direction':'down','text':'36.4%'}
    assert change(22,14) == {'direction':'up','text':'57.1%'}
    assert change(5,0)['text'] == 'From zero' and change(0,0)['text'] == '0.0%'
    assert change(None,4) is None


def test_overview_refunds_item_prices_provider_splits_and_zero_values(monkeypatch):
    from app.order_status import Status
    from app.models import CustomerOrderPayment
    from decimal import Decimal
    from copy import deepcopy
    statuses = {}
    with SessionLocal.begin() as db:
        for n,(day,amount,refund,currency,status) in enumerate([
            ('2026-11-27','30','0','USD','PAID'),('2026-11-28','60','10','USD','PARTIALLY_REFUNDED'),
            ('2026-11-28','19','0','CAD','PAID'),('2026-11-28','50','50','USD','REFUNDED'),
            ('2026-11-28','150','0','USD','PENDING')]):
            raw = fixture_order()
            raw.update(id=str(n),name=f'W{n}',createdAt=day,displayFinancialStatus=status,sales_amount=amount,
                       sales_refunded=refund,source_financial_status=status)
            raw['currentTotalPriceSet']['shopMoney'].update(currencyCode=currency,amount=amount)
            line = raw['lineItems']['nodes'][0]
            line.update(id=f'L{n}',currentQuantity=2,line_total='11.50',unit_price='8.00')
            if n == 1:
                raw['lineItems']['nodes'].append(dict(deepcopy(line),id='L1b',title='Extra gift',sku='Extra',line_total='0'))
            order = record_order(db,raw,source='airtable')
            if n == 1:
                order.items[0].provider='printway'
                order.items[1].provider_hint='dreamship'
                statuses[order.id]=Status('ready')
                assert db.get(CustomerOrderPayment,order.id).net == Decimal('50')
        monkeypatch.setattr('app.order_status.status_index', lambda *args: statuses)
        sales=dashboard_sales(db,'today',date(2026,11,28))
        assert sales['comparison']['orders']['text']=='300.0%'
        assert sales['comparison']['revenue']==[
            {'value':'19.00 CAD','previous':'0.00 CAD','change':{'direction':'up','text':'From zero'}},
            {'value':'50.00 USD','previous':'30.00 USD','change':{'direction':'up','text':'66.7%'}}]
        assert sales['daily']['revenue']==sales['comparison']['revenue']
        assert sales['work_queue'][0]['printers']==['Dreamship','Printway']
        assert sales['work_queue'][0]['value']=='60.00 USD'
        assert [v['value'] for v in sales['products'][0]['revenue']]==['11.50 CAD','11.50 USD']
        assert sales['products'][1]['revenue'][0]['value']=='0.00 USD'
