"""Remember automatic checks for display. Staff dispatch still rechecks every source."""
from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import selectinload

from . import order_actions
from .db import SessionLocal
from .ingestion import obj
from .models import DirectSku, Item, Job, Order, OrderCheckResult, TeeinblueFulfillment
from .order_status import PRINTIFY_FULFILLMENT, Status, fulfillment
from .printify_catalog import mapped_item


def local_issue(db, order, mappings=None):
    for item in order.items:
        if item.remaining <= 0:
            continue
        mapping = mappings.get(item.sku) if mappings is not None else db.get(DirectSku, item.sku)
        if item.provider == 'printify':
            if not mapped_item(db, item, mapping):
                return 'SKU mapping requires attention'
        elif item.provider not in order_actions.PROVIDERS:
            if item.provider:
                from .models import CatalogProvider
                if db.get(CatalogProvider, item.provider):
                    return 'Arrange fulfillment with catalog-only provider'
            return 'Check provider assignment'
        elif not mapping or not mapping.confirmed or (mapping.provider, mapping.provider_variant_id) != (item.provider, item.variant_id):
            return 'SKU mapping requires attention'
        if not obj(item.designs_json, []) and not item.artwork_overrides:
            return 'Missing print file'
    return ''


def valid(result, version, *, refresh=False):
    if not result or result.version != version:
        return False
    stamp = result.checked_at
    if not stamp.tzinfo:
        stamp = stamp.replace(tzinfo=timezone.utc)
    lifetime = timedelta(hours=3 if refresh else 6)
    if refresh and result.issue:
        lifetime = timedelta(minutes=15)
    return datetime.now(timezone.utc) - stamp < lifetime


def readiness(db, order, mappings=None, checks=None, rules=None):
    issue = local_issue(db, order, mappings)
    if issue:
        return Status(issue=issue)
    row = checks.get(order.id) if checks is not None else db.get(OrderCheckResult, order.id)
    if row is None and not any(i.remaining > 0 and i.provider == 'printify' for i in order.items):
        return Status(detail='Automatic checks pending')
    action = order_actions.describe(db, order, set(), None, rules=rules)
    fresh = valid(row, action['check_version'])
    if action['manual_printify']:
        return Status(issue=row.issue if fresh else '', detail=PRINTIFY_FULFILLMENT)
    if not fresh:
        return Status(detail='Automatic checks pending')
    return Status(issue=row.issue) if row.issue else Status('ready')


def remember(db, order, action, started):
    # An approval-only checklist can omit the dispatch-mode check.
    errors = [check['detail'] for check in action['checked'] if check['level'] == 'error']
    if (action['rules'].test_mode and any(p != 'dreamship' for p in action['groups'])) or (
            action['groups'] and not action['rules'].test_mode and not action['rules'].live_enabled):
        errors.append('Dispatch disabled for the selected mode')
    insert = pg_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
    stmt = insert(OrderCheckResult).values(order_id=order.id, version=action['check_version'],
                                            checked_at=started, issue=(errors[0][:200] if errors else ''))
    db.execute(stmt.on_conflict_do_update(index_elements=['order_id'],
               set_={k:getattr(stmt.excluded, k) for k in ('version','checked_at','issue')},
               where=OrderCheckResult.checked_at <= started))
    db.info.get('order_status', {}).pop(order.id, None)


def check_next_order():
    with SessionLocal() as db:
        query = (select(Order).outerjoin(OrderCheckResult)
                 .where(Order.cancelled.is_(False), Order.fulfillment.in_(('', 'UNFULFILLED')),
                        Order.payment == 'PAID', Order.items.any(Item.remaining > 0),
                        ~Order.jobs.any(Job.status != 'ready'),
                        ~Order.teeinblue_fulfillment.has(TeeinblueFulfillment.blocks_dispatch.is_(True)))
                 .options(selectinload(Order.items), selectinload(Order.jobs))
                 .order_by(OrderCheckResult.checked_at.asc().nullsfirst(), Order.id))
        for order in db.scalars(query):
            if fulfillment(order) or local_issue(db, order):
                continue
            action = order_actions.describe(db, order, set(), None)
            if valid(db.get(OrderCheckResult, order.id), action['check_version'], refresh=True):
                continue
            started = datetime.now(timezone.utc)
            order_actions.inspect(db, order, action)
            remember(db, order, action, started)
            db.commit()
            return True
    return False


def run_checks(stop):
    while not stop.is_set():
        try:
            worked = check_next_order()
        except Exception as exc:
            logging.getLogger(__name__).warning('Order readiness check interrupted: %s', type(exc).__name__)
            worked = False
        stop.wait(5 if worked else 90)
