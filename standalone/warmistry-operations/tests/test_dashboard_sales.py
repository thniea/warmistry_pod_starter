import json
from datetime import date

import httpx
from sqlalchemy import select

from app import airtable
from app.dashboard_sales import CATALOG, dashboard_sales, date_range, refresh_catalog, shop_date
from app.db import SessionLocal
from app.ingestion import record_order
from app.models import OrderSales, State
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
        assert report['products'] == [{'title':'Published product', 'units':5,
                                       'url':'https://warmistry.com/products/published'}]
        assert dashboard_sales(db, 'last_month', today)['products'][0]['units'] == 9
        assert dashboard_sales(db, 'today', today)['products'][0]['units'] == 3
    html = client.get('/?period=all').text
    assert 'Top 10 sản phẩm bán chạy' in html and 'Hoạt động mới' not in html
    assert 'https://warmistry.com/products/published' in html
    assert html.count('Tổng giá trị') == 6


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
