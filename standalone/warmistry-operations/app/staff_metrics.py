"""Staff activity and order-level metrics, using attributable audit evidence."""
import re
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import String, cast, func, literal, or_, select, union_all

from .dashboard_sales import SHOP_TIME
from .models import Activity, CustomerEntry, Order, OrderListSource, User


ACTIVITY_FILTERS = {
    '': 'All actions', 'review': 'Print approval', 'dispatch': 'Dispatch',
    'mapping': 'Providers and SKU mapping', 'customer': 'Customer data',
    'login': 'Sign-in and sessions', 'account': 'Team administration',
    'design': 'Design work', 'notes': 'Notes and customer service',
}

# event: (filter, action, result)
EVENTS = {
    'review': ('review', 'Approved print file', 'Approved'),
    'review_returned': ('review', 'Returned print file for correction', 'Returned'),
    'approval_rework': ('review', 'Prior approval reopened', 'Review required'),
    'dispatched': ('dispatch', 'Sent order to provider', 'Submitted'),
    'uncertain': ('dispatch', 'Attempted dispatch', 'Needs reconciliation'),
    'dispatch_failed': ('dispatch', 'Attempted dispatch', 'Failed'),
    'dispatch_blocked': ('dispatch', 'Attempted dispatch', 'Blocked'),
    'reconciled': ('dispatch', 'Reconciled provider order', 'Reconciled'),
    'mapping': ('mapping', 'Updated item mapping', 'Saved'),
    'provider_override': ('mapping', 'Changed suggested provider', 'Applied'),
    'provider_proposal': ('mapping', 'Proposed a provider change', 'Proposed'),
    'reconcile_source_providers': ('mapping', 'Reconciled provider assignments', 'Completed'),
    'sku_mapping': ('mapping', 'Updated SKU mapping', 'Saved'),
    'mapping_approved': ('mapping', 'Approved SKU mapping', 'Approved'),
    'mapping_draft': ('mapping', 'Saved mapping draft', 'Saved'),
    'customer_data_viewed': ('customer', 'Viewed contact details', 'Viewed'),
    'customer_export': ('customer', 'Exported customer data', 'Exported'),
    'login': ('login', 'Signed in', 'Signed in'),
    'logout': ('login', 'Signed out', 'Signed out'),
    'staff_signout': ('login', 'Signed account out on all devices', 'Sessions revoked'),
    'staff_activity_export': ('account', 'Exported staff activity', 'Exported'),
    'staff_create': ('account', 'Created staff account', 'Created'),
    'staff_role': ('account', 'Changed staff role', 'Updated'),
    'staff_reset': ('account', 'Reset account password', 'Reset'),
    'staff_suspend': ('account', 'Suspended staff account', 'Suspended'),
    'staff_activate': ('account', 'Reactivated staff account', 'Active'),
    'staff_revoke': ('account', 'Revoked staff access', 'Revoked'),
    'permission_matrix': ('account', 'Changed role permissions', 'Saved'),
    'operating_mode': ('account', 'Changed dispatch mode', 'Updated'),
    'dispatch_policy': ('account', 'Changed dispatch policy', 'Updated'),
    'design_checked': ('design', 'Checked design', 'Checked'),
    'artwork_replaced': ('design', 'Replaced print file', 'Saved'),
    'artwork_restored': ('design', 'Restored Teeinblue file', 'Restored'),
    'ai_artwork_selected': ('design', 'Selected artwork draft', 'Selected'),
    'photo_window_registered': ('design', 'Registered photo mask', 'Saved'),
    'order_note': ('notes', 'Added order note', 'Saved'),
    'customer_note': ('notes', 'Added customer note', 'Saved'),
    'customer_complaint': ('notes', 'Recorded complaint', 'Opened'),
    'customer_resolved': ('notes', 'Resolved complaint', 'Resolved'),
    'customer_email_sent': ('notes', 'Recorded customer email', 'Recorded'),
    'customer_email_bounced': ('notes', 'Recorded email delivery failure', 'Recorded'),
    'customer_email_restored': ('notes', 'Reconfirmed email', 'Recorded'),
}
ORDER_WORK = {code for code, (group, _, _) in EVENTS.items()
              if group in ('design', 'dispatch', 'mapping', 'review', 'notes')}
ORDER_WORK -= {'approval_rework', 'dispatch_failed', 'dispatch_blocked', 'uncertain'}


def record_rework(db, item):
    """Attribute an invalidated approval to its original reviewer, in the same transaction."""
    if not item.reviewed or not item.reviewed_by or item.remaining <= 0:
        return
    order = item.order
    if not order or order.cancelled or order.fulfillment == 'FULFILLED' or order.payment in ('VOIDED', 'REFUNDED'):
        return
    if order.teeinblue_fulfillment and order.teeinblue_fulfillment.blocks_dispatch:
        return
    if any(j.provider == item.provider and j.status != 'ready' for j in order.jobs):
        return
    db.add(Activity(order_id=item.order_id, actor=str(item.reviewed_by),
                    event='approval_rework', detail=f'Previous approval reopened for item {item.id}'))


def _utc(stamp):
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _midnight(day):
    return datetime.combine(day, time.min, SHOP_TIME).astimezone(timezone.utc)


def _boundaries(now):
    today = _utc(now).astimezone(SHOP_TIME).date()
    return _midnight(today), _midnight(today - timedelta(days=today.weekday())), _midnight(today.replace(day=1))


def _aliases(user):
    return (str(user.id), user.email.lower())


def _history(user_ids):
    # New events use immutable user IDs. Older actions sometimes used the login email.
    # A display name by itself is insufficient for attributing a historical event.
    activities = (select(User.id.label('uid'), Activity.id.label('seq'), literal('activity').label('source'),
                         Activity.created_at.label('at'), Activity.event.label('event'),
                         Activity.order_id.label('oid'), literal(None).cast(User.id.type).label('cid'),
                         Activity.detail.label('detail'))
                  .select_from(User).join(Activity, or_(Activity.actor == cast(User.id, String),
                      func.lower(Activity.actor) == func.lower(User.email))).where(User.id.in_(user_ids)))
    entries = (select(CustomerEntry.actor_id, CustomerEntry.id, literal('customer'), CustomerEntry.created_at,
                      literal('customer_') + CustomerEntry.kind, CustomerEntry.order_id,
                      CustomerEntry.customer_id, literal('')).where(CustomerEntry.actor_id.in_(user_ids)))
    return union_all(activities, entries).subquery()


def _action(event):
    if event in EVENTS:
        return EVENTS[event][1]
    return event.replace('_', ' ').capitalize()


def staff_directory_metrics(db, users, now=None):
    result = {u.id: {'week_orders': 0, 'last_at': None, 'last_action': ''} for u in users}
    if not result:
        return result
    now = _utc(now or datetime.now(timezone.utc))
    _, week, _ = _boundaries(now)
    rows = _history(list(result)).c
    processed = (select(rows.uid, func.count(func.distinct(rows.oid)))
                 .where(rows.at >= week, rows.at <= now, rows.event.in_(ORDER_WORK)).group_by(rows.uid))
    for uid, count in db.execute(processed):
        result[uid]['week_orders'] = count
    latest = select(rows.uid, rows.at, rows.event, func.row_number().over(
        partition_by=rows.uid, order_by=(rows.at.desc(), rows.source, rows.seq.desc())).label('rank')
    ).where(rows.at <= now, rows.event != 'approval_rework').subquery()
    for uid, at, event in db.execute(select(latest.c.uid, latest.c.at, latest.c.event).where(latest.c.rank == 1)):
        result[uid].update(last_at=at, last_action=_action(event))
    return result


def staff_kpis(db, user, now=None):
    now = _utc(now or datetime.now(timezone.utc))
    today, week, month = _boundaries(now)
    actor = func.lower(Activity.actor).in_(_aliases(user))
    approvals = (select(Activity.order_id.label('oid'), func.min(Activity.created_at).label('first_at'),
                        func.max(Activity.created_at).label('last_at'))
                 .where(actor, Activity.event == 'review', Activity.order_id.is_not(None),
                        Activity.created_at <= now).group_by(Activity.order_id).subquery())
    counts = db.execute(select(*(func.count().filter(approvals.c.last_at >= bound)
                                 for bound in (today, week, month)))).one()
    # Calculate elapsed time in Python for identical timezone arithmetic on SQLite/Postgres.
    times = (select(approvals.c.first_at, OrderListSource.placed_at)
             .join(OrderListSource, OrderListSource.order_id == approvals.c.oid)
             .where(approvals.c.first_at >= month, OrderListSource.placed_at.is_not(None),
                    OrderListSource.placed_at <= approvals.c.first_at))
    elapsed = [(_utc(end) - _utc(start)).total_seconds() / 60 for end, start in db.execute(times)]
    # A rework can be followed by a second successful approval. Compare it to the
    # first approval *in the cohort*, not the most recent approval for that order.
    cohort = (select(Activity.order_id.label('oid'), func.min(Activity.created_at).label('in_month'))
              .where(actor, Activity.event == 'review', Activity.created_at >= month,
                     Activity.order_id.is_not(None), Activity.detail.endswith(' [rework tracked]'),
                     Activity.created_at <= now).group_by(Activity.order_id).subquery())
    tracked = db.scalar(select(func.count()).select_from(cohort))
    rework = db.scalar(select(func.count(func.distinct(Activity.order_id))).select_from(Activity)
                       .join(cohort, cohort.c.oid == Activity.order_id)
                       .where(actor, Activity.event == 'approval_rework',
                              Activity.created_at >= cohort.c.in_month, Activity.created_at <= now))
    overrides = db.scalar(select(func.count(Activity.id)).where(actor, Activity.event == 'provider_override',
                          Activity.created_at >= month, Activity.created_at <= now))
    day_count, week_count, month_count = counts
    return dict(today=day_count, week=week_count, month=month_count,
                average_minutes=round(sum(elapsed) / len(elapsed), 1) if elapsed else None,
                timed_orders=len(elapsed), reviewed_orders=tracked, reworked_orders=rework,
                rework_rate=round(100 * rework / tracked, 1) if tracked else None,
                overrides=overrides)


def _date_limit(value, following=False):
    if not value:
        return None
    try:
        day = value if type(value) is date else date.fromisoformat(value)
        return _midnight(day + timedelta(days=int(following)))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('Enter a valid date.') from exc


def _timeline_row(at, event, oid, order_name, cid, detail):
    action = _action(event)
    result = EVENTS.get(event, ('', action, 'Recorded'))[2]
    target = order_name or (f'Order {oid}' if oid else '')
    url = f'/orders/{oid}' if oid else ''
    if event in ('provider_override', 'provider_proposal') and detail:
        action += ' · ' + detail[:180]
    if not target:
        if cid:
            target, url = f'Customer {cid}', f'/customers/{cid}'
        elif event.startswith('staff_') or event in ('customer_data_viewed', 'customer_export', 'dispatch_policy', 'operating_mode', 'sku_mapping', 'mapping_approved', 'mapping_draft'):
            target = detail[:220] or 'Workspace'
            if event.startswith('staff_') and (staff_id := re.search(r'(?:account|staff) #(\d+)\b', detail, re.I)):
                url = f'/staff/{staff_id[1]}'
            if event == 'customer_data_viewed' and (customer_id := re.fullmatch(r'Viewed contact details for customer #(\d+)\.', detail)):
                target, url = f'Customer {customer_id[1]}', f'/customers/{customer_id[1]}'
        elif event == 'permission_matrix':
            target = 'Permissions matrix'
        elif event in ('login', 'logout'):
            target = 'Staff session'
        else:
            target = 'Workspace'
    return dict(at=at, action=action, object=target, url=url, result=result)


def staff_timeline(db, user, category='', date_from=None, date_to=None, page=1, page_size=50):
    if category not in ACTIVITY_FILTERS:
        raise ValueError('Choose a valid action filter.')
    start, end = _date_limit(date_from), _date_limit(date_to, True)
    if start and end and start >= end:
        raise ValueError('The end date must be on or after the start date.')
    history = _history([user.id])
    rows = history.c
    filters = []
    if category:
        filters.append(rows.event.in_([k for k, (g, _, _) in EVENTS.items() if g == category]))
    if start:
        filters.append(rows.at >= start)
    if end:
        filters.append(rows.at < end)
    total = db.scalar(select(func.count()).select_from(history).where(*filters))
    query = (select(rows.at, rows.event, rows.oid, Order.name, rows.cid, rows.detail)
             .outerjoin(Order, Order.id == rows.oid).where(*filters)
             .order_by(rows.at.desc(), rows.source, rows.seq.desc()))
    pages = 1
    if page_size is not None:
        page_size = max(1, min(100, page_size))
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(max(1, page), pages)
        query = query.offset((page - 1) * page_size).limit(page_size)
    return dict(rows=[_timeline_row(*r) for r in db.execute(query)],
                page=page, pages=pages, total=total)
