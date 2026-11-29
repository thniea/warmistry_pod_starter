"""Dashboard sales by the Warmistry shop's business date and storefront product."""
from calendar import monthrange
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import re
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select, true

from .models import CatalogProvider, CustomerOrderPayment, Item, Job, Order, OrderListSource, OrderSales, State, TeeinblueFulfillment
from .operations_queue import queue_counts

SHOP_TIME = ZoneInfo('America/Los_Angeles')
PERIODS = {'month': 'This month', 'last_month': 'Last month', 'today': 'Today',
           'yesterday': 'Yesterday', 'week': 'Last 7 days', '14days': 'Last 14 days',
           '30days': 'Last 30 days', 'all': 'All time', 'custom': 'Custom dates'}
CATALOG = 'sales_storefront_catalog'


def shop_date(value):
    if not value:
        return None
    try:
        if isinstance(value, str) and len(value) == 10:
            return date.fromisoformat(value)
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return (stamp.astimezone(SHOP_TIME) if stamp.tzinfo else stamp).date()
    except ValueError:
        return None


def product_id(value):
    match = re.fullmatch(r'(?:gid://shopify/Product/)?([1-9][0-9]*)', str(value or '').strip())
    return match[1] if match else ''


def line_revenue(line, qty, currency):
    total = line.get('line_total')
    money = (line.get('discountedUnitPriceAfterAllDiscountsSet') or {}).get('shopMoney') or {}
    unit = money.get('amount') if money.get('currencyCode') == currency else line.get('unit_price')
    try:
        if total not in (None, ''):
            value = Decimal(str(total))
        elif unit not in (None, ''):
            value = Decimal(str(unit)) * qty
        else:
            # Shopify REST webhooks supply total line discount allocations on the
            # original quantity. Do not estimate the share on a refunded line.
            price = (line.get('price_set') or {}).get('shop_money') or {}
            if price.get('currency_code', currency) != currency:
                return None
            discounts = sum(Decimal(str(a['amount'])) for a in line.get('discount_allocations', []))
            if discounts and qty != line.get('quantity'):
                return None
            value = Decimal(str(price.get('amount', line.get('price')))) * qty - discounts
    except (InvalidOperation, KeyError, TypeError):
        return None
    return str(value) if value.is_finite() and 0 <= value < 10**18 else None


def record_sale(db, order, raw, items):
    sale = db.get(OrderSales, order.id)
    if sale is None:
        sale = OrderSales(order_id=order.id)
        db.add(sale)
    day = shop_date(raw.get('createdAt') or raw.get('created_at'))
    if day:
        sale.sale_day = day
    money = (raw.get('currentTotalPriceSet') or {}).get('shopMoney') or {}
    amount = raw.get('sales_amount', money.get('amount', raw.get('total_price')))
    try:
        value = Decimal(str(amount))
        sale.amount = value if value.is_finite() and abs(value) < 10**18 else None
    except InvalidOperation:
        sale.amount = None

    source = db.get(OrderListSource, order.id)
    if source is None:
        source = OrderListSource(order_id=order.id)
        db.add(source)
    for value in (raw.get('createdAt'), raw.get('created_at'), raw.get('source_created_at')):
        if value and len(str(value)) > 10:
            try:
                stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
            except ValueError:
                continue
            if stamp.tzinfo and (not day or stamp.astimezone(SHOP_TIME).date() == day):
                source.placed_at = stamp.astimezone(timezone.utc)
                break
    if items is None:
        return
    ids = json.loads(source.product_ids or '{}')
    for line in items:
        pid = product_id(line.get('product_id') or (line.get('product') or {}).get('id'))
        if pid and line.get('id'):
            ids[str(line['id'])] = pid
    source.product_ids = json.dumps(ids)
    status = str(raw.get('source_financial_status') or order.payment).lower().replace(' ', '_')
    sold = []
    if not order.cancelled and not raw.get('test') and status in ('paid', 'fullypaid', 'partially_refunded', 'partiallyrefunded'):
        for line in items:
            qty = int(line.get('currentQuantity', line.get('current_quantity', line.get('quantity', 0))))
            if qty > 0:
                pid = product_id(line.get('product_id') or (line.get('product') or {}).get('id'))
                sold.append([pid, (line.get('title') or line.get('name') or '').strip(),
                             str(line.get('sku') or ''), qty, line_revenue(line, qty, order.currency)])
    sale.sold_items = json.dumps(sold, ensure_ascii=False)


def refresh_catalog(db, http):
    """Publish only a complete catalog. On failure the worker keeps the last good copy."""
    row = db.get(State, CATALOG)
    now = datetime.now(timezone.utc)
    cached = json.loads(row.value) if row else {}
    if 'campaigns' in cached and now - datetime.fromisoformat(cached['updated']) < timedelta(hours=6):
        return
    query = """query Products($after: String) {
      products(first: 100, after: $after) {
        nodes { id title handle onlineStoreUrl variants(first:1){nodes{sku}} featuredImage { url(transform: {maxWidth: 120, maxHeight: 120}) } }
        pageInfo { hasNextPage endCursor }
      }
    }"""
    cursor = None
    products = {}
    images = {}
    campaigns = {}
    while True:
        response = http.post('https://warmistry.com/api/2026-10/graphql.json',
                             json={'query': query, 'variables': {'after': cursor}})
        response.raise_for_status()
        result = response.json()
        if result.get('errors'):
            raise ValueError('Storefront catalog query failed')
        page = result['data']['products']
        for node in page['nodes']:
            pid = product_id(node['id'])
            handle = node['handle']
            if pid and re.fullmatch(r'[\w%-]+', handle) and node.get('onlineStoreUrl'):
                products[pid] = [node['title'], handle]
                variants = (node.get('variants') or {}).get('nodes') or []
                campaign = re.fullmatch(r'4nv_([0-9]+)_[0-9]+', str(variants[0].get('sku') or '')) if variants else None
                if campaign:
                    campaigns[campaign[1]] = pid
                image = (node.get('featuredImage') or {}).get('url')
                if image and image.startswith('https://'):
                    images[pid] = image
        if not page['pageInfo']['hasNextPage']:
            break
        next_cursor = page['pageInfo']['endCursor']
        if not next_cursor or next_cursor == cursor:
            raise ValueError('Incomplete storefront catalog')
        cursor = next_cursor
    value = json.dumps({'updated': now.isoformat(), 'products': products, 'images': images, 'campaigns': campaigns}, ensure_ascii=False)
    if row:
        row.value = value
    else:
        db.add(State(key=CATALOG, value=value))


def date_range(period, today):
    tomorrow = today + timedelta(days=1)
    month = today.replace(day=1)
    if period == 'last_month':
        return (month - timedelta(days=1)).replace(day=1), month
    if period == 'all':
        return None, None
    if period == 'yesterday':
        return today - timedelta(days=1), today
    start = {'today': today, 'week': today - timedelta(days=6),
             '14days': today - timedelta(days=13), '30days': today - timedelta(days=29), 'month': month}
    return start.get(period, month), tomorrow


@dataclass(frozen=True)
class OrderPeriod:
    key: str
    first: date | None
    last: date | None

    @property
    def label(self):
        if self.first is None:
            return 'All order dates'
        if self.first == self.last:
            return self.first.strftime('%b %d, %Y')
        return f"{self.first:%b %d, %Y} – {self.last:%b %d, %Y}"

    def sales_filter(self):
        if self.first is None:
            return true()
        return OrderSales.sale_day.between(self.first, self.last)

    def order_filter(self, order_id):
        if self.first is None:
            return true()
        return order_id.in_(select(OrderSales.order_id).where(self.sales_filter()).correlate(None))

    def includes(self, day):
        return self.first is None or self.first <= day <= self.last


class PeriodError(ValueError):
    pass


def order_period(key, today, start='', end=''):
    if key == 'custom':
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
        except ValueError:
            raise PeriodError('Choose both a start date and an end date.') from None
        if first > last:
            raise PeriodError('The end date must be on or after the start date.')
        return OrderPeriod(key, first, last)
    key = key if key in PERIODS else 'month'
    first, until = date_range(key, today)
    return OrderPeriod(key, first, until - timedelta(days=1) if until else None)


def previous_period(window):
    if window.first is None or window.first == date.min:
        return None
    end = window.first - timedelta(days=1)
    if window.key in ('month', 'last_month'):
        first = end.replace(day=1)
        # A completed month compares to the whole prior month. Month to date
        # compares to the corresponding dates, capped at the prior month end.
        if window.last.day < monthrange(window.last.year, window.last.month)[1]:
            end = first.replace(day=min(window.last.day, end.day))
    else:
        first = date.fromordinal(max(1, end.toordinal() - (window.last-window.first).days))
    return OrderPeriod('previous', first, end)


def change(current, previous):
    if previous is None or current is None:
        return None
    if current == previous:
        return {'direction':'flat', 'text':'0.0%'}
    direction = 'up' if current > previous else 'down'
    text = f'{abs(Decimal(current - previous) * 100 / previous):,.1f}%' if previous else 'From zero'
    return {'direction':direction, 'text':text}


def paid_revenue(db, window):
    payment = CustomerOrderPayment
    net = case(((payment.currency == Order.currency) & (payment.source_updated >= Order.source_updated), payment.net))
    amount = func.coalesce(net, case((Order.payment == 'PAID', OrderSales.amount)))
    rows = db.execute(select(Order.currency, func.count(), func.count(amount), func.sum(amount))
        .select_from(Order).outerjoin(OrderSales, Order.id == OrderSales.order_id)
        .outerjoin(payment, Order.id == payment.order_id)
        .where(window.sales_filter(), Order.cancelled.is_(False), payment.test.is_not(True),
               Order.payment.in_(('PAID','PARTIALLY_REFUNDED'))).group_by(Order.currency))
    return {currency: total if priced == count else None for currency, count, priced, total in rows}


def revenue_rows(current, previous=None):
    currencies = sorted(set(current) | set(previous or {})) or ['USD']
    rows = []
    for currency in currencies:
        value = current.get(currency, 0)
        before = previous.get(currency, 0) if previous is not None else None
        rows.append({'value':f'{value:,.2f} {currency}' if value is not None else 'Unavailable · ' + currency,
                     'previous':f'{before:,.2f} {currency}' if before is not None else None,
                     'change':change(value, before)})
    return rows


def order_totals(db, condition=None):
    query = (select(Order.currency, func.count(Order.id), func.count(OrderSales.amount),
                    func.sum(OrderSales.amount)).outerjoin(OrderSales, OrderSales.order_id == Order.id)
             .group_by(Order.currency).order_by(Order.currency))
    if condition is not None:
        query = query.where(condition)
    count = missing = 0
    amounts = []
    for currency, orders, priced, total in db.execute(query):
        count += orders
        missing += orders - priced
        if total is not None:
            amounts.append(f'{total:,.2f} {currency}')
    return {'count': count, 'value': ' · '.join(amounts) if amounts else ('—' if count else '0.00 USD'),
            'missing': missing}


def top_products(db, window):
    row = db.get(State, CATALOG)
    storefront = json.loads(row.value) if row else {}
    catalog = storefront.get('products', {})
    images = storefront.get('images', {})
    campaigns = storefront.get('campaigns', {})
    by_title = defaultdict(set)
    for pid, (title, _) in catalog.items():
        by_title[title.strip().casefold()].add(pid)
    query = select(OrderSales.sold_items, Order.currency).join(Order, Order.id == OrderSales.order_id).where(OrderSales.sold_items != '[]')
    query = query.where(window.sales_filter())
    counts = Counter()
    titles = {}
    amounts = defaultdict(Counter)
    incomplete = defaultdict(set)
    for entries, currency in db.execute(query):
        for pid, title, sku, qty, *price in json.loads(entries):
            ids = by_title.get(title.casefold(), set())
            campaign = re.fullmatch(r'4nv_(\d+)_(\d+)', sku)
            if not pid and campaign:
                pid = campaigns.get(campaign[1], '')
            if not pid and len(ids) == 1:
                pid = next(iter(ids))
            key = pid or ('campaign:' + campaign[1] if campaign else 'title:' + (title.casefold() or sku))
            counts[key] += qty
            if price and price[0] is not None:
                amounts[key][currency] += Decimal(price[0])
            else:
                incomplete[key].add(currency)
            titles[key] = catalog[key][0] if key in catalog else title or sku
    return [{'title': titles[k], 'units': counts[k], 'image': images.get(k, ''),
             'revenue':revenue_rows(dict(amounts[k]) | dict.fromkeys(incomplete[k])),
             'url': 'https://warmistry.com/products/' + catalog[k][1] if k in catalog else ''}
            for k in sorted(counts, key=lambda k: (-counts[k], titles[k].casefold(), k))[:5]]


def order_volume(db, window):
    counts = dict(db.execute(select(OrderSales.sale_day, func.count(OrderSales.order_id))
                             .where(OrderSales.sale_day.is_not(None), window.sales_filter())
                             .group_by(OrderSales.sale_day)).all())
    first = window.first or min(counts, default=None)
    last = window.last or max(counts, default=None)
    if first is None:
        return [], 'Day'
    span = (last - first).days + 1
    # Use daily bars through a full calendar month. Longer histories use larger
    # buckets and label the exact dates covered by the first and last bar.
    buckets = []
    if span <= 112:
        step = 1 if span <= 31 else 7
        unit = 'Day' if step == 1 else '7-day interval'
        for offset in range(0, span, step):
            start = first + timedelta(days=offset)
            end = first + timedelta(days=min(span - 1, offset + step - 1))
            buckets.append((start, end, str(start.day) if step == 1 else start.strftime('%b %d')))
    else:
        months = (last.year - first.year) * 12 + last.month - first.month + 1
        step = 1 if months <= 24 else 12 * ((last.year - first.year) // 24 + 1)
        unit = 'Month' if step == 1 else ('Year' if step == 12 else f'{step // 12}-year interval')
        month = (first.year - 1) * 12 + (first.month - 1 if step == 1 else 0)
        while month <= (last.year - 1) * 12 + last.month - 1:
            start = max(first, date(month // 12 + 1, month % 12 + 1, 1))
            month += step
            end = last if month >= (last.year - 1) * 12 + last.month else date(month // 12 + 1, month % 12 + 1, 1) - timedelta(days=1)
            buckets.append((start, end, start.strftime('%b %y' if step == 1 else '%Y')))
    series = []
    sales = iter(sorted(counts.items()))
    entry = next(sales, None)
    for start, end, label in buckets:
        count = 0
        while entry and entry[0] <= end:
            count += entry[1]
            entry = next(sales, None)
        series.append(dict(day=start, end=end, label=label, count=count))
    return series, unit


ACTIVE_JOBS = ('submitted', 'accepted', 'production', 'partial')
ACTIVE_TIB = ('sending', 'partially_sending', 'sent', 'partially_sent', 'partial')
FINISHED_TIB = ('fulfilled', 'cancelled', 'not_eligible', 'restocked')


def active_provider_orders(db, window, states):
    """Combine supplier jobs and per-line Teeinblue evidence for open production orders."""
    from .ingestion import obj
    from .direct_fulfillment import PROVIDERS as supported
    open_order = (window.order_filter(Order.id) & Order.cancelled.is_(False) & (Order.fulfillment != 'FULFILLED') &
                  ~Order.teeinblue_fulfillment.has(TeeinblueFulfillment.status.in_(FINISHED_TIB)))
    jobs = db.execute(select(Job.order_id, Job.provider, Job.status, Job.submitted_snapshot).join(Order)
                      .where(open_order, Job.provider.in_(supported)))
    active, finished = set(), set()
    for order_id, provider, status, snapshot in jobs:
        if obj(snapshot).get('test_order'):
            continue
        if status in ACTIVE_JOBS:
            active.add((order_id, provider))
        elif status in ('shipped', 'delivered', 'cancelled'):
            finished.add((order_id, provider))

    from .order_status import seller_line_milestone
    observed = db.execute(select(TeeinblueFulfillment.order_id, TeeinblueFulfillment.status,
                                 TeeinblueFulfillment.lines_json, Order.fulfillment).join(Order)
                          .where(window.order_filter(Order.id), Order.cancelled.is_(False),
                                 TeeinblueFulfillment.status.not_in(('cancelled','not_eligible','restocked')),
                                 TeeinblueFulfillment.blocks_dispatch.is_(True)))
    original = func.lower(func.coalesce(func.nullif(Item.provider_hint, ''), Item.provider))
    sources = {(oid, item_id): provider for oid, item_id, provider in db.execute(
        select(Item.order_id, Item.id, original).where(window.order_filter(Item.order_id)))}
    for order_id, status, lines, store_stage in observed:
        for line in json.loads(lines).values():
            provider = (line.get('provider') or sources.get((order_id, line.get('item_id'))) or '').lower()
            stage = line.get('status')
            if provider == 'dreamship' and (line.get('dreamship_receipt') or stage == 'fulfilled'):
                if (getattr(states.get(order_id), 'key', '') == 'sent'
                        and seller_line_milestone(line, provider) == 'sent'):
                    active.add((order_id, provider))
                continue
            if store_stage == 'FULFILLED' or status in FINISHED_TIB:
                continue
            active_line = stage in ACTIVE_TIB or (status in ('sending', 'sent') and stage in (None, '', 'unknown'))
            if active_line and not line.get('tracking') and provider in supported:
                active.add((order_id, provider))
    return active - finished


def queue_printers(db, order_ids):
    names = dict(db.execute(select(CatalogProvider.key, CatalogProvider.name)).all())
    labels = defaultdict(set)
    from .source_routing import observed_providers
    observed = {o.id:observed_providers(o) for o in db.scalars(select(Order).where(Order.id.in_(order_ids)))}
    for oid, iid, assigned, hint in db.execute(select(Item.order_id, Item.id, Item.provider, Item.provider_hint)
            .where(Item.order_id.in_(order_ids), Item.remaining > 0)):
        key = (assigned or observed[oid].get(iid) or hint or '').strip().lower()
        labels[oid].add(names.get(key) or ('Unassigned' if not key or key == 'unassigned' else
                         'Check assignment' if key in ('unknown','conflict') else key.capitalize()))
    return labels


def dashboard_sales(db, period='month', today=None, *, start='', end=''):
    today = today or datetime.now(SHOP_TIME).date()
    window = order_period(period, today, start, end)
    from .order_status import PRINTIFY_FULFILLMENT, status_index
    states = status_index(db, window.order_filter(Order.id))
    active = active_provider_orders(db, window, states)
    workload = Counter(provider for _, provider in active)
    ready = [oid for oid, status in states.items() if status.key == 'ready']
    flagged = [oid for oid, status in states.items() if status.issue]
    manual = {oid for oid, status in states.items() if status.detail == PRINTIFY_FULFILLMENT}
    filters = {'total': true(), 'ready': Order.id.in_(ready),
               'sent': Order.id.in_([oid for oid, status in states.items() if status.key == 'sent']),
               'attention': Order.id.in_(flagged)}
    for name, day in [('today', today), ('yesterday', today - timedelta(days=1))]:
        if window.includes(day):
            filters[name] = OrderSales.sale_day == day
    totals = {name: order_totals(db, window.sales_filter() & condition) for name, condition in filters.items()}
    prior = previous_period(window)
    prior_count = order_totals(db, prior.sales_filter())['count'] if prior else None
    comparison = {'period':prior, 'previous_orders':prior_count, 'orders':change(totals['total']['count'],prior_count),
                  'revenue':revenue_rows(paid_revenue(db, window), paid_revenue(db, prior) if prior else None)}
    daily = None
    if window.includes(today):
        day = OrderPeriod('today', today, today)
        yesterday = previous_period(day)
        before = totals.get('yesterday') or order_totals(db, yesterday.sales_filter())
        daily = {'yesterday':before, 'orders':change(totals['today']['count'], before['count']),
                 'revenue':revenue_rows(paid_revenue(db, day), paid_revenue(db, yesterday))}
    series, unit = order_volume(db, window)
    # Use the same period and readiness results as the cards and order filters.
    priority = db.execute(
        select(Order.id, Order.name, OrderSales.sale_day, OrderSales.amount, Order.currency)
        .outerjoin(OrderSales, OrderSales.order_id == Order.id)
        .outerjoin(OrderListSource, OrderListSource.order_id == Order.id)
        .where(Order.id.in_(set(ready) | set(flagged) | manual))
        .order_by(case((Order.id.in_(flagged), 0), else_=1), OrderSales.sale_day.asc().nullslast(),
                  OrderListSource.placed_at.asc().nullslast(), Order.id)
        .limit(6)).all()
    printers = queue_printers(db, [r.id for r in priority])
    work_queue = [{'id': oid, 'name': name, 'day': day, 'issue': states[oid].issue, 'manual': oid in manual,
                   'printers':sorted(printers[oid]) or ['Unassigned'],
                   'value':f'{amount:,.2f} {currency}' if amount is not None else '—'}
                  for oid, name, day, amount, currency in priority]
    undated = db.scalar(select(func.count(Order.id)).outerjoin(OrderSales)
                        .where(OrderSales.sale_day.is_(None))) if window.first is None else 0
    return {'cards': totals, 'comparison':comparison, 'daily':daily, 'products': top_products(db, window), 'period': window.key,
            'window': window, 'days': series, 'chart_unit': unit, 'work_queue': work_queue,
            'queue': queue_counts(db, window.order_filter(Item.order_id)),
            'workload': {name.title(): workload[name] for name in ('printway', 'dreamship', 'merchize', 'printify') if name in ('printway','dreamship') or workload[name]},
            'undated': undated, 'today': today}
