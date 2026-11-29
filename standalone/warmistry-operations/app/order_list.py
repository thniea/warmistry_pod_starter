"""Order queue filters, queue ages and public storefront thumbnails."""
from collections import defaultdict
from datetime import datetime, timezone
import json
import re
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from .dashboard_sales import CATALOG, SHOP_TIME
from .models import Item, Job, Order, OrderListSource, OrderSales, State, TeeinblueFulfillment
from .operations_queue import review_lines
from .order_status import current_status, status_index, STAGES
from .source_routing import get_routes, source_for

TABS = {'': 'All', **STAGES, 'attention': 'Needs attention'}
PROVIDERS = {'printway': 'Printway', 'dreamship': 'Dreamship', 'merchize': 'Merchize', 'printify': 'Printify (legacy)',
             'unknown': 'Unknown provider'}
def wait_badge(stamp, now):
    if not stamp:
        return None
    stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    seconds = max(0, int((now - stamp).total_seconds()))
    hours, minutes = divmod(seconds // 60, 60)
    return {'start': int(stamp.timestamp()), 'label': f'Waiting {hours}h {minutes}m' if hours else f'Waiting {minutes}m',
            'color': 'green' if seconds < 900 else 'yellow' if seconds <= 1800 else 'red',
            'placed': stamp.astimezone(SHOP_TIME).strftime('%d/%m/%Y %H:%M %Z')}


def storefront_catalog(db):
    source = db.get(State, CATALOG)
    catalog = json.loads(source.value) if source else {}
    titles = defaultdict(list)
    for pid, entry in catalog.get('products', {}).items():
        titles[entry[0].strip().casefold()].append(pid)
    return catalog.get('images', {}), titles


def storefront_thumb(item, product_ids, images, titles):
    pid = product_ids.get(item.shopify_id)
    matches = titles.get(item.title.strip().casefold(), [])
    if not pid and len(matches) == 1:
        pid = matches[0]
    return images.get(pid, '')


def variant_chips(variant):
    chips = []
    for value in (variant or '').split(' / '):
        value = value.strip()
        if not value or value.casefold() in ('default', 'default title'):
            continue
        if '/' in value and value.isupper():
            value = ' / '.join(part.capitalize() if len(part) > 3 else part for part in value.split('/'))
        chips.append(value)
    return chips


# Teeinblue's Size option can also contain the shape, sides or orientation.
SHAPE_NAMES = {
    'circle': 'Round', 'circular': 'Round', 'round': 'Round', 'heart': 'Heart',
    'square': 'Square', 'rectangle': 'Rectangle', 'rectangular': 'Rectangle',
    'oval': 'Oval', 'star': 'Star', 'hexagon': 'Hexagon', 'hexagonal': 'Hexagon',
    'scalloped': 'Scalloped', 'bone': 'Bone', 'custom shape': 'Custom shape',
}
SHAPE_WORD = re.compile(r'(?<![a-z])(' + '|'.join(SHAPE_NAMES) + r')(?![a-z])', re.I)
SIZE_VALUE = re.compile(
    r'(?<![a-z0-9])(?:\d+(?:\.\d+)?\s*["″]?\s*[x×]\s*\d+(?:\.\d+)?|'
    r'\d+(?:\.\d+)?\s*(?:oz|inch(?:es)?|in|cm|mm)\b)|'
    r'^(?:one size|xs|s|m|l|xl|xxl|[2-9]xl)$', re.I)


def line_options(variant_title, route):
    """Use the exact Teeinblue variant, with saved order options for older lines."""
    route = route if route and not route.get('changed') else {}
    variant = route.get('variant') or []
    size = str(variant[3] or '').strip() if len(variant) > 3 else ''
    choices = [v.strip() for v in (variant_title or '').split(' / ') if v.strip()]
    if size.casefold() in ('', 'default', 'default title'):
        # Teeinblue groups the variant type, color and size using spaced slashes.
        # Scan backwards to keep the full size option (including face count).
        size = next((v for v in reversed(choices) if SIZE_VALUE.search(v)
                     or ('/' in v and SHAPE_WORD.search(v))), '')
    for source in (size, ' / '.join(choices), route.get('name') or ''):
        shapes = {SHAPE_NAMES[m.lower()] for m in SHAPE_WORD.findall(source)}
        if shapes:
            return size, next(iter(shapes)) if len(shapes) == 1 else ''
    return size, ''


def placed_label(stamp, sale_day):
    if stamp:
        return stamp['placed']
    return sale_day.strftime('%d/%m/%Y') if sale_day else ''


def drawer_context(db, order):
    metadata = db.get(OrderListSource, order.id)
    active = current_status(order).key in ('', 'ready') and order.payment == 'PAID'
    stamp = wait_badge(metadata.placed_at if metadata else None, datetime.now(timezone.utc))
    sales = db.get(OrderSales, order.id) if not stamp else None
    images, titles = storefront_catalog(db)
    ids = json.loads(metadata.product_ids) if metadata else {}
    return dict(waiting=active, stamp=stamp, placed=placed_label(stamp, sales.sale_day if sales else None),
                thumbs={i.id: storefront_thumb(i, ids, images, titles) for i in order.items})


def listing(db, q, status, provider, stage, page, *, search_email=True, window=None):
    q = q.strip()[:100]
    from .models import CatalogProvider
    providers = {**PROVIDERS, **dict(db.execute(select(CatalogProvider.key, CatalogProvider.name)).all())}
    provider = provider if provider in providers else ''
    legacy_stage = {'fulfilled':'shipped', 'cancelled':'canceled', 'production':'sent', 'partial':'sent',
                    'pending_review':'ready', 'reviewed':'ready'}
    if stage in ('reconcile','unpaid','refunded'):
        status, stage = 'attention', ''
    stage = legacy_stage.get(stage, stage)
    stage = stage if stage in STAGES else ''
    if status == 'released' and not stage:
        stage = 'sent'
    if status == 'needs_review':
        status = 'ready'
    base = [window.order_filter(Order.id)] if window else []
    if q:
        match = Order.name.icontains(q, autoescape=True) | Order.customer_name.icontains(q, autoescape=True)
        if search_email:
            match |= Order.customer_email.icontains(q, autoescape=True)
        base.append(match)
    if provider:
        factory = func.lower(func.coalesce(func.nullif(Item.provider_hint, ''), Item.provider, ''))
        base.append(Order.items.any(factory == ('' if provider == 'unknown' else provider)))
    index = status_index(db, *base)
    # Counts reflect the search, provider and date range across all result pages.
    counts = dict.fromkeys(TABS, 0)
    counts[''] = len(index)
    for state in index.values():
        if state.key:
            counts[state.key] += 1
        if state.issue:
            counts['attention'] += 1
    if stage:
        status = ''
    elif status in STAGES:
        stage, status = status, ''
    ids = [oid for oid, state in index.items() if not stage or state.key == stage]
    if status in ('missing_mapping', 'missing_files'):
        line_orders = db.scalars(select(Item.order_id).where(Item.id.in_(review_lines(status)))).all()
        ids = list(set(ids).intersection(line_orders))
    elif status == 'attention':
        ids = [oid for oid,s in index.items() if s.issue]
    else:
        status = ''
    count = len(ids)
    page = max(1, min(page, max(1, (count + 49) // 50)))
    query = (select(Order, OrderListSource, OrderSales.sale_day)
             .outerjoin(OrderListSource, OrderListSource.order_id == Order.id)
             .outerjoin(OrderSales, OrderSales.order_id == Order.id)
             .options(selectinload(Order.items), selectinload(Order.jobs))
             .where(Order.id.in_(ids)).order_by(OrderListSource.placed_at.desc().nullslast(), Order.created_at.desc(), Order.id.desc())
             .offset((page - 1) * 50).limit(50))
    images, titles = storefront_catalog(db)
    routes = get_routes(db)
    now = datetime.now(timezone.utc)
    rows = []
    for order, metadata, sale_day in db.execute(query):
        active = index[order.id].key in ('', 'ready') and order.payment == 'PAID'
        ids = json.loads(metadata.product_ids) if metadata else {}
        lines = []
        for item in order.items:
            size, shape = line_options(item.variant, source_for(routes, item.sku))
            lines.append(dict(item=item, size=size, shape=shape, image=storefront_thumb(item, ids, images, titles),
                              provider=item.provider_hint or item.provider))
        stamp = wait_badge(metadata.placed_at if metadata else None, now)
        rows.append(dict(order=order, lines=lines, image=lines[0]['image'] if lines else '',
                         time=stamp, placed=placed_label(stamp, sale_day), waiting=active))

    def list_url(**changes):
        params = dict(q=q, status=status, provider=provider, stage=stage)
        if window:
            params.update(start=window.first.isoformat(), end=window.last.isoformat())
        params.update(changes)
        query = urlencode({k: v for k, v in params.items() if v})
        return '/orders' + ('?' + query if query else '')

    return dict(rows=rows, counts=counts, tabs=TABS, providers=providers, stages=STAGES,
                page=page, count=count, q=q, provider=provider, status=status, stage=stage, list_url=list_url, window=window)
