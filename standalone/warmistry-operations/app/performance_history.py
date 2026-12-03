"""Small, retryable, read-only supplier lookups for completed direct jobs predating timing capture."""
from datetime import datetime, timedelta
from time import monotonic

from sqlalchemy import String, cast, or_, select

from .db import SessionLocal
from .fulfillment_times import UTC
from .ingestion import obj
from .models import Job, Order, State
from .providers import adapter
from .workflows import apply_provider_status


def backfill(providers, limit=5, budget=24, client=None):
    now = datetime.now(UTC)
    prefix = 'performance_history_v1:'
    with SessionLocal() as db:
        key = prefix + cast(Job.id, String)
        ids = db.scalars(select(Job.id).join(Order, Job.order_id == Order.id).outerjoin(State, State.key == key)
            .where(Order.cancelled.is_(False), Job.provider.in_(providers), Job.status == 'delivered',
                   Job.remote_id != '', or_(State.key.is_(None), State.value < now.isoformat()))
            .order_by(State.value.asc().nullsfirst(), Job.id).limit(limit)).all()
    stats = {'checked':0, 'failed':0}
    started = monotonic()
    for jid in ids:
        if monotonic()-started >= budget:
            break
        with SessionLocal() as db:
            job = db.get(Job, jid)
            test = obj(job.submitted_snapshot,{}).get('test_order')
        retry = 'done'
        if not test:
            try:
                response = adapter(job.provider, client).get(job)
                if str(response.get('remote_id') or '') != job.remote_id:
                    raise ValueError('Unverified supplier order')
                if response.get('external_ref') and response['external_ref'] not in (job.supplier_reference,job.supplier_reference.lstrip('#')):
                    raise ValueError('Supplier order reference mismatch')
                apply_provider_status(jid,'',response.get('shipments'),job.remote_id,'timing history',
                                      accepted_at=response.get('accepted_at'),shipping_service=response.get('shipping_service'))
                stats['checked'] += 1
            except Exception:
                stats['failed'] += 1
                retry = (now+timedelta(days=1)).isoformat()
        with SessionLocal.begin() as db:
            db.merge(State(key=prefix+str(jid), value=retry))
    return stats
