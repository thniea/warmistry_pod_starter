"""Browser checks for shared navigation, date controls, and responsive dashboard layout."""
from datetime import date
import json
from urllib.parse import urlsplit

from app.db import SessionLocal
from app.models import Order, OrderSales

from playwright.sync_api import expect, sync_playwright


def test_dashboard_across_viewports(auth):
    client, _ = auth
    with SessionLocal.begin() as db:
        order = Order(shopify_id='dashboard-layout', name='#WIT1000', payment='PAID')
        db.add(order)
        db.flush()
        db.add(OrderSales(order_id=order.id, sale_day=date(2026,11,5), amount=120,
                          sold_items=json.dumps([['', 'Personalized family Christmas ornament', 'SKU', 5, '120.00']])))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'workspace.test' or route.request.method != 'GET':
                return route.abort()
            response = client.get(url.path + ('?' + url.query if url.query else ''))
            route.fulfill(status=response.status_code, body=response.content,
                          headers={'Content-Type': response.headers['content-type']})

        page.route('**/*', serve)
        for width in (1440, 820, 390):
            page.set_viewport_size({'width': width, 'height': 900})
            page.goto('https://workspace.test/')
            menu = page.get_by_role('button', name='Menu')
            nav = page.get_by_role('navigation', name='Main navigation')
            if width <= 920:
                expect(nav).to_be_hidden()
                menu.click()
                expect(nav.get_by_role('link', name='Orders', exact=True)).to_be_visible()
                page.keyboard.press('Escape')
                expect(nav).to_be_hidden()
            else:
                expect(nav).to_be_visible()
                expect(menu).to_be_hidden()
            revenue_help = page.get_by_role('button', name='How revenue is calculated')
            tip = page.get_by_role('tooltip').filter(has_text='Paid order totals after refunds')
            revenue_help.focus()
            expect(tip).to_be_visible()
            page.keyboard.press('Escape')
            expect(tip).to_be_hidden()
            revenue_help.click()
            expect(tip).to_be_visible()
            revenue_help.click()
            expect(tip).to_be_hidden()
            select = page.get_by_role('combobox', name='Dashboard order date range')
            start = page.get_by_label('From', exact=True)
            expect(start).to_be_hidden()
            select.select_option('custom')
            start.fill('2026-11-01')
            page.get_by_label('Through').fill('2026-11-28')
            page.get_by_role('button', name='Apply').click()
            expect(page.get_by_text('Nov 01, 2026 – Nov 28, 2026', exact=True)).to_be_visible()
            expect(page.get_by_role('heading', name='Work queue')).to_be_visible()
            seller = page.locator('.seller-product')
            expect(seller).to_contain_text('Personalized family Christmas ornament')
            assert seller.bounding_box()['width'] > 100
            expect(page.get_by_role('columnheader', name='Revenue')).to_be_visible()
            assert page.locator('h1').evaluate('el => getComputedStyle(el).textTransform') == 'uppercase'
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.get_by_role('link', name='View all orders').click()
            expect(page.get_by_role('heading', name='Order management')).to_be_visible()
            assert 'start=2026-11-01' in page.url and 'end=2026-11-28' in page.url
        assert not errors
        browser.close()
