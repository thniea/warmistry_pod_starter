"""Order queue filters, queue ages and public storefront thumbnails."""
from collections import defaultdict
from datetime import datetime, timezone
import json
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from .dashboard_sales import CATALOG, SHOP_TIME
from .models import Item, Job, Order, OrderListSource, OrderSales, State, TeeinblueFulfillment
from .operations_queue import needs_attention, review_lines

TABS = {'': 'Tất cả', 'needs_review': 'Cần duyệt', 'released': 'Đã gửi xưởng', 'attention': 'Cần xử lý'}
PROVIDERS = {'printway': 'Printway', 'dreamship': 'Dreamship', 'printify': 'Printify (lịch sử)',
             'unknown': 'Chưa rõ xưởng'}
STAGES = {'pending_review': 'Chờ duyệt file', 'reviewed': 'Đã duyệt file, chờ gửi',
          'unpaid': 'Chờ thanh toán', 'sent': 'Đã gửi xưởng', 'production': 'Đang sản xuất',
          'partial': 'Fulfill một phần', 'fulfilled': 'Đã fulfill / vận chuyển',
          'delivered': 'Đã giao đến khách', 'cancelled': 'Đã hủy', 'refunded': 'Đã hoàn / hủy thanh toán',
          'reconcile': 'Cần đối soát'}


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
    return {'start': int(stamp.timestamp()), 'label': f'Đã chờ {hours}h {minutes}p' if hours else f'Đã chờ {minutes}p',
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


def listing(db, q, status, provider, stage, page):
    q = q.strip()[:100]
    provider = provider if provider in PROVIDERS else ''
    stage = stage if stage in STAGES else ''
    review, attention = in_review(), needs_attention()
    tabs = {'needs_review': review, 'released': released(), 'attention': attention}
    base = []
    if q:
        pattern = '%' + q + '%'
        base.append(Order.name.ilike(pattern) | Order.customer_name.ilike(pattern) | Order.customer_email.ilike(pattern))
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
    now = datetime.now(timezone.utc)
    rows = []
    for order, metadata, sale_day, active in db.execute(query):
        primary = order.items[0] if order.items else None
        ids = json.loads(metadata.product_ids) if metadata else {}
        image = storefront_thumb(primary, ids, images, titles) if primary else ''
        stamp = wait_badge(metadata.placed_at if metadata else None, now)
        names = list(dict.fromkeys((i.provider_hint or i.provider or '').lower() for i in order.items))
        rows.append({'order': order, 'image': image, 'time': stamp, 'placed': placed_label(stamp, sale_day),
                     'waiting': active, 'providers': names})

    def list_url(**changes):
        params = dict(q=q, status=status, provider=provider, stage=stage)
        params.update(changes)
        query = urlencode({k: v for k, v in params.items() if v})
        return '/orders' + ('?' + query if query else '')

    return dict(rows=rows, counts=counts, tabs=TABS, providers=PROVIDERS, stages=STAGES,
                page=page, count=count, q=q, provider=provider, status=status, stage=stage, list_url=list_url)
