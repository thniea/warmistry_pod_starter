"""Customer-order milestones, independent of payment, staff approval and test jobs."""
from dataclasses import dataclass
from sqlalchemy import select, true
from sqlalchemy.orm import object_session, selectinload

from .ingestion import obj
from .models import DirectSku, Order, OrderCheckResult

STAGES = {'ready': 'Ready', 'sent': 'Sent', 'shipped': 'Shipped', 'delivered': 'Delivered', 'canceled': 'Canceled'}
SENT = {'submitted', 'accepted', 'production', 'sent', 'partially_sent', 'partial'}
SHIPPED = {'fulfilled', 'shipped'}
MOVING = {'transit', 'in_transit', 'out_for_delivery', 'available_for_pickup', 'delivered'}


@dataclass(frozen=True)
class Status:
    key: str = ''
    issue: str = ''
    detail: str = ''

    @property
    def label(self):
        return STAGES.get(self.key, '')


def milestone(status, parcels):
    progress = [str(p.get('status') or '').strip().lower().replace(' ', '_').replace('-', '_')
                for p in parcels if isinstance(p, dict)]
    if status in ('cancelled', 'canceled'):
        return 'canceled'
    if status in ('partial', 'partially_sent'):
        return 'sent'
    if status == 'delivered' or (progress and all(s == 'delivered' for s in progress)):
        return 'delivered'
    if status in SHIPPED or (progress and all(s in MOVING for s in progress)):
        return 'shipped'
    if status in SENT or progress:
        return 'sent'
    return ''


def seller_line_milestone(line, provider):
    stage = line.get('status')
    parcels = (line.get('tracking') or {}).values()
    if provider == 'dreamship':
        receipt = line.get('dreamship_receipt') or {}
        if receipt and stage != 'cancelled':
            return milestone(receipt['status'], receipt.get('parcels', []))
        if stage == 'fulfilled' and not (line.get('seller_stage') in (None, 'fulfilled') and parcels):
            # Historical Teeinblue rows can carry an administrative fulfillment flag
            # without any carrier handoff. An actual parcel scan can still advance them.
            stage = 'sent'
    return milestone(stage, parcels)


def fulfillment(order):
    evidence = order.teeinblue_fulfillment
    source = evidence.status if evidence else ''
    report = getattr(order, 'airtable_shipment', None)
    shipment = report.status if report else ''
    canceled_issue = ('Cancellation conflicts with Airtable shipment status'
                      if shipment in MOVING else '')
    if order.cancelled or source in ('cancelled', 'canceled'):
        return Status('canceled', canceled_issue)
    lines = list(obj(evidence.lines_json, {}).values()) if evidence else []
    live_jobs = {}
    issue = ''
    for job in order.jobs:
        if job.status == 'ready':
            continue
        if obj(job.submitted_snapshot, {}).get('test_order'):
            issue = 'Test dispatch on record'
            continue
        if job.needs_attention or job.status in ('attention', 'uncertain', 'creating'):
            issue = 'Dispatch requires reconciliation' if job.status != 'creating' else 'Waiting for printer confirmation'
        live_jobs[job.provider] = job

    steps = []
    used = set()
    observations = {line.get('item_id'): line for line in lines if line.get('item_id')}
    items = [item for item in order.items if item.quantity > 0]
    item_ids = {item.id for item in items}
    by_item = {}
    by_provider = {}
    job_steps = {}
    for provider, job in live_jobs.items():
        job_steps[provider] = milestone(job.status, obj(job.tracking_json, []))
        submitted = obj(job.submitted_snapshot, {}).get('items') or []
        if submitted:
            for row in submitted:
                by_item[row.get('shopify_id')] = provider
        else:
            by_provider[provider] = provider

    dreamship_pending = False

    def line_step(line, provider, job_provider):
        nonlocal dreamship_pending
        if job_provider in job_steps:
            used.add(job_provider)
            step = job_steps[job_provider]
            if step:
                return step
        step = seller_line_milestone(line, provider)
        if provider == 'dreamship' and step == 'sent':
            dreamship_pending = True
        return step

    for item in items:
        line = observations.get(item.id, {})
        provider = item.provider or line.get('provider') or item.provider_hint
        steps.append(line_step(line, line.get('provider') or item.provider_hint or provider,
                               by_item.get(item.shopify_id, by_provider.get(provider))))
    for line in lines:
        if line.get('item_id') not in item_ids:
            steps.append(line_step(line, line.get('provider'), line.get('provider')))
    steps.extend(step for provider, step in job_steps.items() if provider not in used)

    if steps and all(step == 'canceled' for step in steps):
        return Status('canceled', canceled_issue or issue)
    active = [step for step in steps if step != 'canceled']
    if active and all(step == 'delivered' for step in active):
        return Status('delivered', issue)
    printer_pending = any(
        seller_line_milestone(line, 'dreamship') == 'sent'
        for line in lines if line.get('dreamship_receipt'))
    if shipment == 'delivered':
        from .shipment_evidence import uncovered_parcels
        # Airtable may carry just one tracking number on a multi-printer order.
        # A partial fulfillment or a known unsent printer job needs reconciliation.
        if (order.fulfillment == 'FULFILLED' and not printer_pending and not uncovered_parcels(order)
                and all(step in ('shipped', 'delivered', 'canceled') for step in job_steps.values())):
            return Status('delivered', issue)
        issue = issue or 'Verify delivery for all items and tracking numbers'
    if shipment in ('in_transit', 'out_for_delivery') and order.fulfillment == 'FULFILLED' and not live_jobs and not printer_pending:
        return Status('shipped', issue)
    shipped = sum(step in ('shipped', 'delivered') for step in active)
    if (active and shipped == len(active)) or (not live_jobs and source == 'fulfilled' and not dreamship_pending):
        return Status('shipped', issue)
    if any(active) or source in SENT or order.fulfillment == 'PARTIALLY_FULFILLED':
        detail = f'{shipped} of {len(active)} lines shipped' if 0 < shipped < len(active) else ''
        if active and any(active) and not all(active):
            detail = detail or f'{sum(bool(step) for step in active)} of {len(active)} lines sent'
        if not detail and active and all(step == 'sent' for step in active):
            receipts = [line.get('dreamship_receipt', {}).get('status') for line in lines]
            if receipts and all(state == 'accepted' for state in receipts):
                detail = 'Accepted by Dreamship · In production'
        return Status('sent', issue, detail)
    if order.fulfillment == 'FULFILLED':
        return Status(issue='Verify shipment with the printer')
    if issue:
        return Status(issue=issue)
    if (evidence and evidence.blocks_dispatch) or source in ('error', 'paused', 'missing', 'partially_error'):
        return Status(issue='Check Teeinblue fulfillment')
    if order.payment != 'PAID':
        return Status(issue='Check payment')
    if not any(i.remaining > 0 for i in order.items):
        return Status(issue='No remaining units to send')
    return None


def current_status(order, *, mappings=None, checks=None, rules=None):
    db = object_session(order)
    index = db.info.setdefault('order_status', {})
    if order.id not in index:
        from .order_readiness import readiness
        index[order.id] = fulfillment(order) or readiness(db, order, mappings, checks, rules)
    return index[order.id]


def status_index(db, *conditions):
    orders = select(Order).where(*(conditions or (true(),))).options(
        selectinload(Order.items), selectinload(Order.jobs))
    from .dispatch_policy import policy
    rules = policy(db)
    mappings = {row.shopify_sku: row for row in db.scalars(select(DirectSku))}
    checks = {row.order_id: row for row in db.scalars(select(OrderCheckResult).where(
        OrderCheckResult.order_id.in_(select(Order.id).where(*conditions))))}
    return {order.id: current_status(order, mappings=mappings, checks=checks, rules=rules)
            for order in db.scalars(orders.execution_options(yield_per=100))}
