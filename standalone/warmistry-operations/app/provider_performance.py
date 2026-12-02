"""Supplier scorecards computed from live dispatches, verified parcels and original promises."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import ceil
from statistics import median

from sqlalchemy import select

from .catalog_display import presentation
from .fulfillment_times import UTC, db_time, event_times, instant
from .ingestion import obj
from .models import AirtableShipment, FulfillmentRoute, FulfillmentTime, Item, Job, Order, OrderListSource, TeeinblueFulfillment
from .order_status import MOVING, milestone, seller_line_milestone

NAMES = {'dreamship': 'Dreamship', 'merchize': 'Merchize', 'printify': 'Printify', 'printway': 'Printway'}
SAMPLE_MIN = 10
DAY = 86400


@dataclass
class Parcel:
    number: str
    stage: str = ''
    accepted: datetime | None = None
    handoff: datetime | None = None
    delivered: datetime | None = None

    def observe(self, raw):
        for kind, at in event_times(raw).items():
            previous = getattr(self, kind)
            setattr(self, kind, min(previous, at) if previous else at)
        status = str(raw.get('status') or '').lower().replace('-', '_').replace(' ', '_')
        if self.delivered or status == 'delivered':
            self.stage = 'delivered'
        elif self.stage != 'delivered' and (self.handoff or status in MOVING):
            self.stage = 'shipped'


@dataclass
class Batch:
    oid: int
    name: str
    provider: str
    region: str
    groups: set = field(default_factory=set)
    skus: set = field(default_factory=set)
    printers: set = field(default_factory=set)
    units: int = 0
    items: set = field(default_factory=set)
    parcels: dict = field(default_factory=dict)
    stages: list = field(default_factory=list)
    placed: datetime | None = None
    released: datetime | None = None
    accepted: datetime | None = None
    customer_due: datetime | None = None
    handoff_due: datetime | None = None
    service: str = ''
    live: bool = False
    frozen_items: bool = False
    partial: bool = False
    open_untracked: bool = False

    def add_item(self, key, title, sku, qty, printer):
        if key in self.items:
            return
        self.items.add(key)
        self.units += max(0, int(qty or 0))
        self.groups.add(presentation({}, title or '')['group'] or 'Other')
        if sku:
            self.skus.add(sku)
        if printer:
            self.printers.add(str(printer))

    @property
    def stage(self):
        if self.partial or self.open_untracked:
            return 'sent'
        stages = self.stages + [p.stage for p in self.parcels.values()]
        if stages and all(s == 'delivered' for s in stages):
            return 'delivered'
        if self.stages and all(s == 'delivered' for s in self.stages) and not any(
                p.stage == 'shipped' for p in self.parcels.values()):
            return 'delivered'
        if self.parcels and all(p.stage == 'delivered' for p in self.parcels.values()) and '' not in self.stages:
            return 'delivered'
        if self.parcels and all(p.stage in ('shipped','delivered') for p in self.parcels.values()) and '' not in self.stages:
            return 'shipped'
        if self.stages and all(s in ('shipped','delivered') for s in self.stages):
            return 'shipped'
        return 'sent' if self.live or any(self.stages) else 'planned'

    def observe(self, raw):
        number = str(raw.get('number') or '').strip().upper()
        if number:
            self.parcels.setdefault(number, Parcel(number)).observe(raw)

    def cohort(self):
        if not self.region or not self.service or len(self.groups) != 1 or 'Other' in self.groups:
            return None
        if self.provider == 'printify' and len(self.printers) != 1:
            return None
        return self.provider, tuple(sorted(self.printers)), tuple(self.groups), self.region, self.service


def destination(address):
    country = address.get('countryCodeV2') or address.get('country_code') or address.get('countryCode')
    state = address.get('provinceCode') or address.get('province_code')
    return '-'.join(str(x).upper() for x in (country, state) if x) if country else ''


def load_batches(db, ids=None):
    """Use projections, not the artwork and customer relationships of the order ORM."""
    if ids is not None and not ids:
        return []
    def rows(model, cols, oid):
        q = select(*cols).select_from(model)
        return db.execute(q if ids is None else q.where(oid.in_(ids)))
    orders = {oid:(name, destination(obj(shipping, {}))) for oid, name, shipping, canceled in
              rows(Order, (Order.id, Order.name, Order.shipping_json, Order.cancelled), Order.id) if not canceled}
    placed = {oid:db_time(at) for oid,at in rows(OrderListSource, (OrderListSource.order_id,OrderListSource.placed_at),
                                                  OrderListSource.order_id) if at}
    batches = {}
    excluded = set()
    def batch(oid, provider):
        provider = (provider or 'unassigned').lower()
        key = oid, provider
        if oid not in orders or key in excluded:
            return None
        if key not in batches:
            name, region = orders[oid]
            batches[key] = Batch(oid, name, provider, region, placed=placed.get(oid))
        return batches[key]

    for oid, provider, status, snapshot, tracking in rows(Job, (Job.order_id, Job.provider, Job.status,
                                                           Job.submitted_snapshot, Job.tracking_json), Job.order_id):
        data = obj(snapshot, {})
        if status in ('cancelled', 'canceled') or data.get('test_order') or data.get('is_reprint') is True:
            excluded.add((oid, provider))
            continue
        if status in ('ready', 'uncertain', 'creating'):
            continue
        b = batch(oid, provider)
        if not b:
            continue
        parcels = obj(tracking, [])
        b.live = True
        b.partial = status == 'partial'
        b.stages.append(milestone(status, parcels))
        b.released = instant(data.get('released_at'))
        b.region = destination((data.get('order') or {}).get('shipping') or {}) or b.region
        b.service = str(data.get('shipping_service') or '')
        b.frozen_items = bool(data.get('items'))
        for i in data.get('items') or []:
            b.add_item(i.get('shopify_id') or i.get('sku'), i.get('title'), i.get('sku'),
                       i.get('quantity'), i.get('print_provider_id'))
        for p in parcels:
            b.observe(p)

    line_providers = {}
    canceled_lines = set()
    for oid, status, raw in rows(TeeinblueFulfillment, (TeeinblueFulfillment.order_id, TeeinblueFulfillment.status,
                                                      TeeinblueFulfillment.lines_json), TeeinblueFulfillment.order_id):
        if status in ('cancelled', 'canceled'):
            orders.pop(oid, None)
            continue
        for line in obj(raw, {}).values():
            provider = line.get('provider') or ''
            stage = seller_line_milestone(line, provider)
            if stage == 'canceled' or line.get('is_reprint') is True:
                canceled_lines.add(line.get('item_id'))
                continue
            if provider and line.get('item_id'):
                line_providers[line['item_id']] = provider
            if not provider or not stage:
                continue
            b = batch(oid, provider)
            if b:
                if not b.live:
                    b.stages.append(stage)
                    b.open_untracked |= stage == 'sent' and not line.get('tracking')
                    b.partial |= line.get('status') in ('partial','partially_sent')
                for p in (line.get('tracking') or {}).values():
                    b.observe(p)

    for oid, iid, sid, provider, hint, title, sku, qty, printer in rows(Item, (Item.order_id, Item.id,
            Item.shopify_id, Item.provider, Item.provider_hint, Item.title, Item.sku, Item.quantity,
            Item.print_provider_id), Item.order_id):
        if iid in canceled_lines or (oid, provider) in excluded:
            continue
        b = batch(oid, line_providers.get(iid) or provider or hint)
        if b and (not b.live or not b.frozen_items or sid in b.items):
            b.add_item(sid, title, sku, qty, printer)

    # Reuse order-level delivery evidence only for the tracking numbers it actually covers.
    for oid, state, numbers, confirmed in rows(AirtableShipment, (AirtableShipment.order_id, AirtableShipment.status,
                          AirtableShipment.numbers, AirtableShipment.printer_delivered), AirtableShipment.order_id):
        delivered = {str(n).upper() for n in (confirmed or [])}
        if state == 'delivered':
            delivered.update(str(n).upper() for n in (numbers or []))
        if delivered:
            for provider in NAMES:
                b = batches.get((oid, provider))
                if b:
                    for n in b.parcels.keys() & delivered:
                        b.parcels[n].stage = 'delivered'

    times = rows(FulfillmentTime, (FulfillmentTime.order_id, FulfillmentTime.provider, FulfillmentTime.parcel,
                                    FulfillmentTime.kind, FulfillmentTime.at), FulfillmentTime.order_id)
    promises = {}
    for oid, provider, number, kind, at in times:
        at = db_time(at)
        if kind == 'delivery_due':
            promises[oid] = at
            continue
        b = batches.get((oid, provider))
        if b:
            if kind in ('accepted','handoff_due') and not number:
                setattr(b, kind, at)
            elif number in b.parcels and kind in ('accepted','handoff','delivered'):
                p = b.parcels[number]
                existing = getattr(p, kind)
                setattr(p, kind, min(existing, at) if existing else at)
                p.observe({})
    services = {(oid,provider):service for oid,provider,service in rows(FulfillmentRoute,
                (FulfillmentRoute.order_id,FulfillmentRoute.provider,FulfillmentRoute.service),FulfillmentRoute.order_id)}
    for b in batches.values():
        if b.stage == 'planned':
            import os
            b.service = {'dreamship':'economy', 'printify':'1', 'printway':os.getenv('PRINTWAY_SHIPPING_SERVICE','US')}.get(b.provider,'')
        b.service = services.get((b.oid,b.provider),b.service).strip().lower()
        b.customer_due = promises.get(b.oid)
    return [b for b in batches.values() if b.oid in orders]


def duration(start, end):
    return (end-start).total_seconds() / DAY if start and end and start <= end else None


def percentile(values, p=.9):
    return sorted(values)[ceil(len(values)*p)-1] if values else None


def risks(batches, now):
    result = []
    for b in batches:
        handed = b.stage == 'delivered' or (b.stage == 'shipped' and b.parcels and
                                            all(p.stage in ('shipped','delivered') for p in b.parcels.values()))
        for due, resolved, reason in (
                (b.handoff_due, handed, 'Verify carrier handoff'),
                (b.customer_due, b.stage == 'delivered', 'Check delivery with carrier' if b.stage == 'shipped'
                 else 'Check production and delivery' if b.stage == 'sent' else 'Review order before dispatch')):
            if due and not resolved and due <= now + timedelta(days=2):
                result.append((due, b, reason, 'Past due' if due < now else 'Due within 48h'))
    return sorted(result, key=lambda row:(row[0],row[1].oid,row[1].provider,row[2]))


def overview_risks(db, now):
    ids = set(db.scalars(select(FulfillmentTime.order_id).where(FulfillmentTime.kind.in_(
        ('handoff_due', 'delivery_due')), FulfillmentTime.at <= now+timedelta(days=2))))
    return risks(load_batches(db, ids), now)


def sample_pairs(b, p):
    accepted = p.accepted or b.accepted
    return {'production':(accepted,p.handoff), 'transit':(p.handoff,p.delivered),
            'total':(accepted,p.delivered)}


def score(batches, days, now, providers):
    since = now - timedelta(days=days)
    result = []
    for provider in providers:
        group = [b for b in batches if b.provider == provider]
        spans = defaultdict(list)
        rated = {k:[0,0,0] for k in ('handoff','delivered')}
        open_batches = [b for b in group if b.stage == 'sent']
        units = 0
        # Four complete Monday–Sunday UTC weeks; exclude the partial current week.
        week_end = (now-timedelta(days=now.weekday())).replace(hour=0,minute=0,second=0,microsecond=0)
        start_weeks = week_end-timedelta(weeks=4)
        weekly = [0,0,0,0]
        workflow_times = []
        for b in group:
            wait = duration(b.placed,b.released)
            if wait is not None and since <= b.released <= now:
                workflow_times.append(wait)
            if b.stage in ('shipped', 'delivered') and b.parcels and all(p.handoff for p in b.parcels.values()):
                handed = max(p.handoff for p in b.parcels.values())
                if since <= handed <= now:
                    units += b.units
                if start_weeks <= handed < week_end:
                    weekly[(handed-start_weeks).days//7] += b.units
            for p in b.parcels.values() or [Parcel('')]:
                for key, (start, end) in sample_pairs(b,p).items():
                    span = duration(start, end)
                    if span is not None and since <= end <= now:
                        spans[key].append(span)
                for kind, due, end in (('handoff',b.handoff_due,p.handoff),('delivered',b.customer_due,p.delivered)):
                    if due and since <= due <= now:
                        rated[kind][2] += 1
                        if end and end <= now:
                            rated[kind][1] += 1
                            rated[kind][0] += int(end <= due)
                        elif kind == 'delivered' and p.handoff and due < p.handoff <= now:
                            # A parcel handed over after its delivery promise is already late.
                            rated[kind][1] += 1
        active_weeks = sum(n > 0 for n in weekly)
        weekly_rate = sum(weekly)/4 if active_weeks >= 3 else None
        backlog = sum(b.units for b in open_batches)
        result.append(dict(provider=provider, weekly_rate=weekly_rate, active_weeks=active_weeks,
                           backlog_weeks=backlog/weekly_rate if weekly_rate else None, preparation=(median(workflow_times),percentile(workflow_times),len(workflow_times))
                           if workflow_times else None, open=len(open_batches), units=backlog,
                           throughput=units, rated=rated, spans={key:(median(v),percentile(v),len(v))
                           for key,v in spans.items()}, parcels=sum(len(b.parcels) for b in group),
                           promised=sum(bool(b.customer_due) for b in group), batches=len(group)))
    return result


def estimates(batches, now):
    """Historical survival conditional on the elapsed phase, one observation per prior order."""
    cohorts = defaultdict(list)
    for b in batches:
        key = b.cohort()
        if not key or b.stage != 'delivered' or not b.parcels:
            continue
        for phase in ('total','transit','release'):
            samples = [(b.released,p.delivered) if phase == 'release' else sample_pairs(b,p)[phase]
                       for p in b.parcels.values()]
            if all(duration(start,end) is not None and now-timedelta(days=180) <= end <= now for start,end in samples):
                # Estimate completion of the whole provider batch.
                start, end = min(a for a,_ in samples), max(z for _,z in samples)
                cohorts[key,phase].append((b.oid, duration(start,end)))
    output = {}
    for b in batches:
        if not b.customer_due or b.stage not in ('planned','sent','shipped') or not b.cohort():
            continue
        phase = 'transit' if b.stage == 'shipped' else 'total'
        if phase == 'transit':
            if not b.parcels or not all(p.handoff for p in b.parcels.values()):
                continue
            anchor = min(p.handoff for p in b.parcels.values())
        elif b.stage == 'planned':
            phase, anchor = 'release', now
        elif b.accepted:
            anchor = b.accepted
        else:
            phase, anchor = 'release', b.released
        elapsed = duration(anchor, now)
        if elapsed is None:
            continue
        samples = [span for oid,span in cohorts[b.cohort(),phase] if oid != b.oid and span >= elapsed]
        if len(samples) >= SAMPLE_MIN:
            budget = (b.customer_due-anchor).total_seconds()/DAY
            output[b.oid,b.provider] = (round(100*sum(d <= budget for d in samples)/len(samples)),
                                        len(samples),anchor+timedelta(days=percentile(samples)))
    return output
