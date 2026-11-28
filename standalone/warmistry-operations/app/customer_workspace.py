"""Customer directory and profiles, scoped to the stored customer identity."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import re
from urllib.parse import urlencode
from uuid import uuid4, UUID

from fastapi import HTTPException
from sqlalchemy import DateTime, case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from .customer_payments import spend_expression
from .dashboard_sales import SHOP_TIME
from .ingestion import obj, safe_http_url
from .models import Activity, Customer, CustomerEntry, CustomerOrderPayment, Item, Job, Order, OrderListSource, OrderSales, TeeinblueFulfillment
from .teeinblue import _customization_ids
from .tracking import drawer_shipments
from .ui_text import activity_detail

KINDS = {'note':'Internal note', 'complaint':'Complaint opened', 'resolved':'Complaint resolved',
         'email_sent':'Notification email sent', 'email_bounced':'Email bounced',
         'email_restored':'Email reconfirmed'}
ACTIONS = {'dispatched':'Sent to provider', 'provider_update':'Provider status updated',
           'reconciled':'Provider order reconciled', 'review':'Design approved',
           'artwork_replaced':'Print file replaced', 'artwork_restored':'Print file restored',
           'payment_observed':'Source recorded payment', 'fulfillment_sync':'Teeinblue status synced'}
SORTS = {'recent':'Most recent activity', 'spend':'Total spend (USD)', 'orders':'Order count'}
SIZES = (10, 25, 50, 100)


def local(stamp):
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(SHOP_TIME)


def when(stamp):
    return local(stamp).strftime('%d/%m/%Y %H:%M %Z') if stamp else ''


def source_name(customer):
    if not customer.shopify_id:
        return 'Unknown source'
    return 'Shopify via Airtable' if customer.shopify_id.startswith('airtable:') else 'Shopify'


def date_limit(value, following=False):
    if not value:
        return None
    try:
        day = date.fromisoformat(value) + timedelta(days=int(following))
        return datetime.combine(day, time.min, SHOP_TIME).astimezone(timezone.utc)
    except (OverflowError, ValueError):
        raise HTTPException(422, 'Invalid filter date.')


def directory(db, q, group, processing, complaint, start, end, sort, size, page, *, search_email=True):
    size = size if size in SIZES else 25
    sort = sort if sort in SORTS else 'recent'
    q = q.strip()[:120]
    lower, upper = date_limit(start), date_limit(end, True)
    if lower and upper and lower >= upper:
        raise HTTPException(422, 'The end date must be on or after the start date.')
    # Aggregate independent sources before joining so items and notes cannot multiply order totals.
    numeric = case((Order.currency == 'USD', spend_expression()), else_=0)
    if db.get_bind().dialect.name == 'sqlite':
        stamps = func.coalesce(OrderListSource.placed_at, func.datetime(OrderSales.sale_day))
    else:
        stamps = func.coalesce(OrderListSource.placed_at,
                               func.timezone('America/Los_Angeles', OrderSales.sale_day.cast(DateTime(timezone=False))))
    facts = (select(Order.customer_id.label('cid'), func.count().label('n'),
                    func.sum(numeric).label('usd'), func.max(stamps).label('placed'))
             .outerjoin(OrderSales, OrderSales.order_id == Order.id)
             .outerjoin(CustomerOrderPayment, CustomerOrderPayment.order_id == Order.id)
             .outerjoin(OrderListSource, OrderListSource.order_id == Order.id)
             .group_by(Order.customer_id).subquery())
    touches = (select(Order.customer_id.label('cid'), func.max(Activity.created_at).label('at'))
               .join(Activity, Activity.order_id == Order.id).where(Activity.event.in_(ACTIONS))
               .group_by(Order.customer_id).subquery())
    entries = (select(CustomerEntry.customer_id.label('cid'), func.max(CustomerEntry.created_at).label('at'))
               .group_by(CustomerEntry.customer_id).subquery())
    # A sync/import timestamp on the customer is only a fallback when no activity is known.
    coalesced = [func.coalesce(col, facts.c.placed, touches.c.at, entries.c.at, Customer.created_at)
                 for col in (facts.c.placed, touches.c.at, entries.c.at)]
    latest = (func.max(*coalesced) if db.get_bind().dialect.name == 'sqlite' else func.greatest(*coalesced))
    n = func.coalesce(facts.c.n, 0)
    query = (select(Customer).outerjoin(facts, facts.c.cid == Customer.id)
             .outerjoin(touches, touches.c.cid == Customer.id).outerjoin(entries, entries.c.cid == Customer.id))
    if q:
        match = Customer.name.icontains(q, autoescape=True)
        if search_email:
            match |= Customer.email.icontains(q, autoescape=True)
        query = query.where(match)
    if group in ('new','returning'):
        query = query.where(n == 1 if group == 'new' else n > 1)
    if processing:
        active_job = Order.jobs.any(Job.status.not_in(('ready','shipped','delivered','cancelled')))
        at_factory = Order.teeinblue_fulfillment.has(TeeinblueFulfillment.status.in_(
            ('sending','partially_sending','sent','partially_sent','partial')))
        unshipped = ~Order.jobs.any(Job.status != 'ready') & Order.items.any(Item.remaining > 0)
        completed = Order.teeinblue_fulfillment.has(TeeinblueFulfillment.status.in_(('fulfilled','cancelled')))
        open_order = (~Order.cancelled & Order.payment.not_in(('VOIDED','REFUNDED')) & ~completed
                      & (active_job | at_factory | ((Order.fulfillment != 'FULFILLED') & unshipped)))
        query = query.where(Customer.id.in_(select(Order.customer_id).where(open_order)))
    if complaint:
        closed = select(CustomerEntry.resolves_id).where(CustomerEntry.resolves_id.is_not(None))
        query = query.where(Customer.id.in_(select(CustomerEntry.customer_id).where(
            CustomerEntry.kind == 'complaint', CustomerEntry.id.not_in(closed))))
    if lower:
        query = query.where(Customer.created_at >= lower)
    if upper:
        query = query.where(Customer.created_at < upper)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, (total + size - 1)//size)
    page = min(max(1, page), pages)
    key = {'orders':n, 'spend':func.coalesce(facts.c.usd,0), 'recent':latest}[sort]
    customers = db.scalars(query.order_by(key.desc(), Customer.id.desc()).offset((page-1)*size).limit(size)).all()
    rows = customer_rows(db, customers)
    params = dict(q=q, group=group, processing=int(processing), complaint=int(complaint),
                  start=start, end=end, sort=sort, size=size)
    def page_url(number):
        return '/customers?' + urlencode({k:v for k,v in {**params,'page':number}.items() if v})
    return dict(rows=rows, count=total, page=page, pages=pages, sizes=SIZES, sorts=SORTS,
                page_url=page_url, **params)


def evidence_custom(item):
    if _customization_ids(obj(item.properties_json, [])):
        return True
    for design in obj(item.designs_json, []):
        url = design.get('url', '') if isinstance(design, dict) else ''
        if url.startswith('https://cdn.teeinblue.com/designs/'):
            return True
    return False


def customer_rows(db, customers):
    ids = [c.id for c in customers]
    if not ids:
        return []
    grouped = defaultdict(list)
    order_query = (select(Order, OrderListSource.placed_at, OrderSales.sale_day, spend_expression(),
                          OrderSales.sold_items, CustomerOrderPayment.test, CustomerOrderPayment.net,
                          CustomerOrderPayment.source_updated)
                   .outerjoin(OrderListSource, OrderListSource.order_id == Order.id)
                   .outerjoin(OrderSales, OrderSales.order_id == Order.id)
                   .outerjoin(CustomerOrderPayment, CustomerOrderPayment.order_id == Order.id)
                   .where(Order.customer_id.in_(ids))
                   .options(selectinload(Order.items), selectinload(Order.jobs)))
    for o, placed, day, amount, sold, test, net, net_at in db.execute(order_query):
        grouped[o.customer_id].append(dict(order=o, stamp=placed, day=day, amount=amount, sold=sold, test=test,
                                           net_known=net is not None and net_at and local(net_at)>=local(o.source_updated),
                                           date=when(placed) or (day.strftime('%d/%m/%Y') if day else '')))
    entries = defaultdict(list)
    for e in db.scalars(select(CustomerEntry).where(CustomerEntry.customer_id.in_(ids))
                        .order_by(CustomerEntry.created_at.desc(), CustomerEntry.id.desc())):
        entries[e.customer_id].append(e)
    return [summary(c, grouped[c.id], entries[c.id]) for c in customers]


def summary(customer, history, entries):
    history.sort(key=lambda h: (local(h['stamp']).date() if h['stamp'] else h['day'] or date.min,
                                local(h['stamp']).isoformat() if h['stamp'] else '', h['order'].id), reverse=True)
    amounts, counts = defaultdict(Decimal), defaultdict(int)
    unknown = cancelled = custom = 0
    from .order_status import fulfillment
    for row in history:
        o = row['order']
        custom += any(evidence_custom(i) for i in o.items)
        milestone = fulfillment(o)
        cancelled += bool(milestone and milestone.key == 'canceled')
        if row['test']:
            continue
        if row['amount'] is not None:
            amounts[o.currency] += row['amount']
            counts[o.currency] += 1
        elif not row['net_known'] and not o.cancelled and (
            o.payment in ('PARTIALLY_PAID','PARTIALLY_REFUNDED')
            or (o.payment == 'PAID' and row['sold'] != '[]')
            or (o.payment == 'PENDING' and row['sold'] not in (None,'','[]'))
        ):
            unknown += 1
    resolved = {e.resolves_id for e in entries if e.resolves_id}
    complaints = [e for e in entries if e.kind == 'complaint']
    opened = [e for e in complaints if e.id not in resolved]
    mail = next((e.kind for e in entries if e.kind in ('email_bounced','email_restored')), '')
    flags = []
    if opened:
        flags.append('Open complaint')
    if cancelled:
        flags.append('Cancelled order')
    if mail == 'email_bounced':
        flags.append('Email bounced')
    if not customer.email:
        flags.append('Missing email')
    elif not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', customer.email.strip()):
        flags.append('Invalid email format')
    def money(average=False):
        if not amounts:
            return '—' if average or unknown else '0.00 USD'
        values = []
        for currency, total in sorted(amounts.items()):
            value = total/counts[currency] if average else total
            values.append(f'{value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):,.2f} {currency}')
        return ' · '.join(values)
    return dict(customer=customer, orders=history, last=history[0] if history else None,
                source=source_name(customer), count=len(history), spent=money(), average=money(True),
                unknown=unknown, custom=custom, cancelled=cancelled, flags=flags, entries=entries,
                open_cases=opened, complaint_orders=len({e.order_id for e in complaints if e.order_id}))


def display_phone(phone, country):
    digits = re.sub(r'[\s().+-]', '', phone or '')
    if digits.isdigit() and ((len(digits)==11 and digits.startswith('1'))
                             or (len(digits)==10 and str(country).upper() in ('US','USA','UNITED STATES','CA','CANADA'))):
        digits = digits[-10:]
        return f'+1 ({digits[:3]}) {digits[3:6]}-{digits[6:]}'
    return phone


def address_rows(customer, history):
    seen = set()
    result = []
    for raw in [customer.address_json, *(h['order'].shipping_json for h in history)]:
        a = obj(raw, {})
        if not isinstance(a, dict):
            continue
        street = [a.get('address1'), a.get('address2')]
        region = a.get('provinceCode') or a.get('province_code') or a.get('province') or a.get('state')
        country = a.get('countryCodeV2') or a.get('country_code') or a.get('countryCode') or a.get('country')
        location = ', '.join(filter(None, [a.get('city'),' '.join(filter(None,[region,a.get('zip')]))]))
        lines = [str(v).strip() for v in [*street, location, country] if v and str(v).strip()]
        key = tuple(' '.join(v.casefold().split()) for v in lines)
        if lines and key not in seen:
            result.append(dict(lines=lines, country=country))
            seen.add(key)
    return result


def assets_for(history):
    assets = []
    for h in history:
        o = h['order']
        seen = set()
        def add(url, kind, title, face=''):
            if not url or (url,kind,title,face) in seen:
                return
            seen.add((url,kind,title,face))
            assets.append(dict(url=url,kind=kind,title=title,face=face,order=o))
        for item in o.items:
            for f in obj(item.designs_json, []):
                if isinstance(f, dict):
                    add(safe_http_url(f.get('url')), 'Design file', item.title, f.get('key',''))
            for prop in obj(item.properties_json, []):
                if not isinstance(prop,dict):
                    continue
                k = str(prop.get('key') or prop.get('name') or '')
                if not re.search(r'upload|customer.?photo|your.?photo|original.?photo',k,re.I):
                    continue
                value = prop.get('value')
                if isinstance(value, str) and value.lstrip().startswith(('[','{')):
                    value = obj(value, [])
                for entry in value if isinstance(value, list) else [value]:
                    url = entry.get('url') if isinstance(entry,dict) else entry
                    add(safe_http_url(url), 'Customer upload', item.title, k)
            for f in item.artwork_overrides:
                add(f'/orders/{o.id}/items/{item.id}/artwork-preview/{f.area}', 'Staff replacement file', item.title, f.area)
            add(safe_http_url(item.preview_url), 'Preview', item.title)
        evidence = o.teeinblue_fulfillment
        if evidence:
            for line in obj(evidence.lines_json, {}).values():
                for f in line.get('unassigned_files', []):
                    add(safe_http_url(f.get('url')), 'Unassigned file', line.get('title') or line.get('sku'), f.get('key',''))
    return assets


def profile(db, customer):
    data = customer_rows(db, [customer])[0]
    history = data['orders']
    addresses = address_rows(customer, history)
    orders = {h['order'].id:h['order'] for h in history}
    timeline = []
    def event(stamp, title, detail='', order=None, actor='', date_only=False):
        timeline.append(dict(stamp=local(stamp) if stamp else None, title=title, detail=detail, order=order,
                             actor=actor, date=(local(stamp).strftime('%d/%m/%Y') if date_only else when(stamp)) if stamp else 'Source time unavailable'))
    activities = db.scalars(select(Activity).join(Order, Activity.order_id == Order.id)
                           .where(Order.customer_id == customer.id, Activity.event.in_(ACTIONS))).all()
    observed_paid, dispatched = set(), set()
    for act in activities:
        o = orders.get(act.order_id)
        if not o:
            continue
        if act.event == 'payment_observed':
            observed_paid.add(o.id)
        if act.event == 'dispatched':
            dispatched.add(o.id)
        event(act.created_at, ACTIONS[act.event], activity_detail(act.detail, act.event), o, act.actor)
    for h in history:
        o = h['order']
        stamp = h['stamp'] or (datetime.combine(h['day'],time.min,SHOP_TIME) if h['day'] else None)
        event(stamp, 'Order placed', order=o, date_only=not h['stamp'])
        if o.payment == 'PAID' and o.id not in observed_paid:
            event(None, 'Paid', order=o)
        tib = o.teeinblue_fulfillment
        if o.id not in dispatched and (tib and tib.status in ('sent','partially_sent','partial','fulfilled')
                or any(j.status in ('submitted','accepted','production','shipped','delivered') for j in o.jobs)):
            event(None, 'Sent to provider', order=o)
        h['shipments'] = drawer_shipments(o)
        observed = obj(tib.lines_json,{}) if tib else {}
        h['providers'] = sorted({str(provider).capitalize() for provider in [
            *(j.provider for j in o.jobs), *(i.provider or i.provider_hint for i in o.items),
            *(line.get('provider') for line in observed.values())] if provider})
    for entry in data['entries']:
        event(entry.created_at, KINDS.get(entry.kind,entry.kind), entry.body, orders.get(entry.order_id), entry.actor_name)
    timeline.sort(key=lambda e:e['stamp'] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return dict(**data, addresses=addresses, phone=display_phone(customer.phone,addresses[0]['country'] if addresses else ''),
                timeline=timeline, assets=assets_for(history), when=when, kinds=KINDS, request_id=str(uuid4()))


def save_entry(db, customer_id, user, kind, body, order_id, resolves_id, request_id):
    if not db.get(Customer,customer_id):
        raise HTTPException(404)
    body = body.strip()
    if kind not in KINDS or not body or len(body)>2000:
        raise HTTPException(422,'Choose an entry type and enter 1 to 2,000 characters.')
    try:
        request_id = str(UUID(request_id))
    except ValueError:
        raise HTTPException(422,'Invalid form. Reload the profile.')
    if order_id and not db.scalar(select(Order.id).where(Order.id==order_id,Order.customer_id==customer_id)):
        raise HTTPException(422,'This order does not belong to this customer.')
    if kind=='complaint' and not order_id:
        raise HTTPException(422,'Select the order associated with the complaint.')
    if kind=='resolved':
        case_entry = db.get(CustomerEntry,resolves_id) if resolves_id else None
        if not case_entry or case_entry.customer_id!=customer_id or case_entry.kind!='complaint':
            raise HTTPException(422,'Select a complaint for this customer.')
        order_id = case_entry.order_id
    else:
        resolves_id = None
    entry = CustomerEntry(customer_id=customer_id,order_id=order_id,kind=kind,body=body,
                          actor_id=user.id,actor_name=user.name or user.email,resolves_id=resolves_id,request_id=request_id)
    db.add(entry)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        prior = db.scalar(select(CustomerEntry).where(CustomerEntry.request_id==request_id))
        if prior and (prior.customer_id, prior.actor_id, prior.kind, prior.body, prior.order_id, prior.resolves_id) == (
                customer_id, user.id, kind, body, order_id, resolves_id):
            return
        raise HTTPException(409,'This form has already been processed. Reopen the profile.')
