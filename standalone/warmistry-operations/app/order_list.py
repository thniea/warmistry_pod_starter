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
from .operations_queue import needs_attention, review_lines
from .source_routing import get_routes, source_for

TABS = {'': 'All', 'needs_review': 'Needs review', 'released': 'Sent to provider', 'attention': 'Needs attention'}
PROVIDERS = {'printway': 'Printway', 'dreamship': 'Dreamship', 'printify': 'Printify (legacy)',
             'unknown': 'Unknown provider'}
STAGES = {'pending_review': 'Awaiting file review', 'reviewed': 'Approved, awaiting dispatch',
          'unpaid': 'Awaiting payment', 'sent': 'Sent to provider', 'production': 'In production',
          'partial': 'Partially fulfilled', 'fulfilled': 'Fulfilled / shipped',
          'delivered': 'Delivered', 'cancelled': 'Cancelled', 'refunded': 'Refunded / voided',
          'reconcile': 'Needs reconciliation'}


def in_review(status='needs_review'):
    return Order.id.in_(select(Item.order_id).where(Item.id.in_(review_lines(status))))


def tib_in(*states):
    return Order.teeinblue_fulfillment.has(TeeinblueFulfillment.status.in_(states))


def job_in(*states):
    return Order.jobs.any(Job.status.in_(states))


def released():
    return (job_in('submitted','accepted','production','partial','shipped','delivered','cancelled','attention')
            | tib_in('sent','partially_sent','partial','fulfilled'))


def stage_filters(review, attention):
    held = Order.teeinblue_fulfillment.has(TeeinblueFulfillment.blocks_dispatch.is_(True))
    cancelled = Order.cancelled.is_(True) | tib_in('cancelled') | job_in('cancelled')
    return {
        'pending_review': review,
        'reviewed': (~review & ~held & ~cancelled & ~Order.jobs.any(Job.status != 'ready')
                     & (Order.payment == 'PAID') & Order.fulfillment.in_(('', 'UNFULFILLED'))
                     & Order.items.any((Item.remaining > 0) & Item.reviewed.is_(True))),
        'unpaid': Order.payment.in_(('PENDING','AUTHORIZED','PARTIALLY_PAID')) & ~cancelled,
        'sent': job_in('submitted','accepted') | tib_in('sent','partially_sent'),
        'production': job_in('production'),
        'partial': job_in('partial') | tib_in('partial') | (Order.fulfillment == 'PARTIALLY_FULFILLED'),
        'fulfilled': job_in('shipped','delivered') | tib_in('fulfilled') | (Order.fulfillment == 'FULFILLED'),
        'delivered': job_in('delivered'), 'cancelled': cancelled,
        'refunded': Order.payment.in_(('VOIDED','REFUNDED')), 'reconcile': attention,
    }


def wait_badge(stamp, now):
    if not stamp:
        return None
    stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    seconds = max(0, int((now - stamp).total_seconds()))
    hours, minutes = divmod(seconds // 60, 60)
    return {'start': int(stamp.timestamp()), 'label': f'Waiting {hours}h {minutes}m' if hours else f'Waiting {minutes}m',
            'color': 'green' if seconds < 900 else 'yellow' if seconds <= 1800 else 'red',
            'placed': stamp.astimezone(SHOP_TIME).strftime('%d/%m/%Y %H:%M %Z')}


def waiting_condition(review, stages):
    return (review | stages['reviewed'] | (
        ~Order.cancelled & Order.fulfillment.in_(('', 'UNFULFILLED'))
        & ~Order.payment.in_(('VOIDED','REFUNDED')) & ~Order.jobs.any(Job.status != 'ready')
        & ~Order.teeinblue_fulfillment.has(TeeinblueFulfillment.blocks_dispatch.is_(True))
        & Order.items.any(Item.remaining > 0)))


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
    review = in_review()
    waiting = waiting_condition(review, stage_filters(review, needs_attention()))
    metadata, active = db.execute(select(OrderListSource, waiting).select_from(Order)
                                  .outerjoin(OrderListSource).where(Order.id == order.id)).one()
    stamp = wait_badge(metadata.placed_at if metadata else None, datetime.now(timezone.utc))
    sales = db.get(OrderSales, order.id) if not stamp else None
    images, titles = storefront_catalog(db)
    ids = json.loads(metadata.product_ids) if metadata else {}
    return dict(waiting=active, stamp=stamp, placed=placed_label(stamp, sales.sale_day if sales else None),
                thumbs={i.id: storefront_thumb(i, ids, images, titles) for i in order.items})


def listing(db, q, status, provider, stage, page, *, search_email=True, window=None):
    q = q.strip()[:100]
    provider = provider if provider in PROVIDERS else ''
    stage = stage if stage in STAGES else ''
    review, attention = in_review(), needs_attention()
    tabs = {'needs_review': review, 'released': released(), 'attention': attention}
    base = [window.order_filter(Order.id)] if window else []
    if q:
        match = Order.name.icontains(q, autoescape=True) | Order.customer_name.icontains(q, autoescape=True)
        if search_email:
            match |= Order.customer_email.icontains(q, autoescape=True)
        base.append(match)
    if provider:
        factory = func.lower(func.coalesce(func.nullif(Item.provider_hint, ''), Item.provider, ''))
        base.append(Order.items.any(factory == ('' if provider == 'unknown' else provider)))
    stages = stage_filters(review, attention)
    if stage:
        base.append(stages[stage])
    badges = db.execute(select(func.count(Order.id),
                        *(func.count(Order.id).filter(c) for c in tabs.values())).where(*base)).one()
    counts = dict(zip(TABS, badges))
    if status in ('missing_mapping', 'missing_files'):
        base.append(in_review(status))
        count = db.scalar(select(func.count(Order.id)).where(*base))
    else:
        status = status if status in TABS else ''
        count = counts[status]
        if status:
            base.append(tabs[status])
    page = max(1, min(page, max(1, (count + 49) // 50)))
    waiting = waiting_condition(review, stages)
    query = (select(Order, OrderListSource, OrderSales.sale_day, waiting.label('waiting'))
             .outerjoin(OrderListSource, OrderListSource.order_id == Order.id)
             .outerjoin(OrderSales, OrderSales.order_id == Order.id)
             .options(selectinload(Order.items), selectinload(Order.jobs))
             .where(*base).order_by(OrderListSource.placed_at.desc().nullslast(), Order.created_at.desc(), Order.id.desc())
             .offset((page - 1) * 50).limit(50))
    images, titles = storefront_catalog(db)
    routes = get_routes(db)
    now = datetime.now(timezone.utc)
    rows = []
    for order, metadata, sale_day, active in db.execute(query):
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

    return dict(rows=rows, counts=counts, tabs=TABS, providers=PROVIDERS, stages=STAGES,
                page=page, count=count, q=q, provider=provider, status=status, stage=stage, list_url=list_url, window=window)
