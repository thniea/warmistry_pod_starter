"""Shared filters for the daily review and reconciliation queues."""
from sqlalchemy import exists, func, select
from .models import DirectSku, Item, Job, Order, TeeinblueFulfillment

HANDLED_TIB_STATUSES = ('sending','partially_sending','sent','partially_sent','partial','fulfilled','cancelled')


def review_lines():
    dispatched = exists(select(Job.id).where(Job.order_id == Item.order_id,
                        Job.provider == Item.provider, Job.status != 'ready'))
    return (select(Item.id).join(Order, Order.id == Item.order_id)
            .where(Order.payment == 'PAID', Order.cancelled.is_(False),
                   Order.fulfillment.in_(('UNFULFILLED', '')), Item.remaining > 0,
                   Item.reviewed.is_(False), ~dispatched,
                   ~Order.teeinblue_fulfillment.has(TeeinblueFulfillment.blocks_dispatch.is_(True))))


def needs_attention():
    return Order.jobs.any(Job.needs_attention.is_(True)) | (
        Order.cancelled.is_(False) & Order.teeinblue_fulfillment.has(
            TeeinblueFulfillment.blocks_dispatch.is_(True)
            & TeeinblueFulfillment.status.not_in(HANDLED_TIB_STATUSES)))


def queue_counts(db):
    verified = (DirectSku.confirmed.is_(True) & (DirectSku.provider == Item.provider)
                & (DirectSku.provider_variant_id == Item.variant_id)
                & DirectSku.provider.in_(('dreamship', 'printway')))
    return db.execute(select(
        func.count(Item.id).label('lines'), func.count(func.distinct(Item.order_id)).label('orders'),
        func.count(Item.id).filter(verified).label('mapped'),
        func.count(Item.id).filter(Item.designs_json.in_(('', '[]')),
                                   ~Item.artwork_overrides.any()).label('missing_files'))
        .outerjoin(DirectSku, DirectSku.shopify_sku == Item.sku).where(Item.id.in_(review_lines()))).one()
