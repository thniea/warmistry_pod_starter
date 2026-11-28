"""Order-level Airtable shipment reports and carrier confirmations for split orders."""
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from .db import SessionLocal
from .models import AirtableShipment, Order
from .tracking import drawer_shipments


def tracking_ids(value):
    # Tracking numbers are identifiers. Keep leading zeroes and never split on hyphens.
    return sorted({n.upper() for n in re.split(r'[,;|\s]+', value or '')
                   if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{3,99}', n)})


def capture_shipment(order, status, numbers):
    state = re.sub(r'[\s-]+', '_', status.strip().lower())
    fact = order.airtable_shipment
    if not fact and not state:
        return
    if not fact:
        fact = order.airtable_shipment = AirtableShipment()
    if state != fact.status or numbers != fact.numbers:
        fact.status, fact.numbers = state[:50], numbers
        fact.checked_at = None


def uncovered_parcels(order):
    fact = order.airtable_shipment
    covered = set(fact.numbers or []) | set(fact.printer_delivered or [])
    parcels = [p for p in drawer_shipments(order) if not p['test']]
    covered.update(p['number'].upper() for p in parcels if str(p['status']).lower() == 'delivered')
    # A parcel known only by URL still needs individual evidence.
    return {p['number'].upper() or p['url'] for p in parcels} - covered


def refresh_delivery_exceptions(http, *, limit=10):
    """Look up historical Dreamship parcels by exact order reference and tracking number."""
    from .providers import Dreamship, ProviderError
    supplier = Dreamship(http)
    now = datetime.now(timezone.utc)
    due = now - timedelta(hours=12)
    with SessionLocal() as db:
        candidates = select(Order).join(AirtableShipment).options(selectinload(Order.jobs)).where(
            AirtableShipment.status == 'delivered', Order.cancelled.is_(False),
            (AirtableShipment.checked_at.is_(None)) | (AirtableShipment.checked_at < due)
        ).order_by(AirtableShipment.checked_at.asc().nullsfirst(), Order.id)
        requests = []
        for order in db.scalars(candidates.execution_options(yield_per=100)):
            missing = uncovered_parcels(order)
            if missing and order.dispatch_reference:
                requests.append((order.id, order.dispatch_reference, missing))
                if len(requests) >= limit:
                    break
    failures = 0
    for oid, ref, missing in requests:
        try:
            delivered = supplier.delivered_by_reference(ref) & missing
        except ProviderError:
            failures += 1
            delivered = set()
        with SessionLocal.begin() as db:
            fact = db.get(AirtableShipment, oid, with_for_update=True)
            if fact:
                fact.checked_at = now
                fact.printer_delivered = sorted(set(fact.printer_delivered) | delivered)
    return {'checked':len(requests), 'errors':failures}
