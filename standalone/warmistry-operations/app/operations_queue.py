"""Shared filters for the daily review and reconciliation queues."""
from sqlalchemy import exists, func, select, true
from .models import DirectSku, Item, Job, Order, TeeinblueFulfillment

HANDLED_TIB_STATUSES = ('sending','partially_sending','sent','partially_sent','partial','fulfilled','cancelled')


def verified_mapping():
    return exists(select(DirectSku.shopify_sku).where(
        DirectSku.shopify_sku == Item.sku, DirectSku.confirmed.is_(True),
        DirectSku.provider == Item.provider, DirectSku.provider_variant_id == Item.variant_id,
        (DirectSku.provider.in_(('dreamship', 'printway', 'merchize')) |
         ((DirectSku.provider == 'printify') & (Item.blueprint_id == DirectSku.fulfillment_catalog_id)
          & (Item.print_provider_id != '')))))


def missing_files():
    return Item.designs_json.in_(('', '[]')) & ~Item.artwork_overrides.any()


def review_lines(status='needs_review'):
    dispatched = exists(select(Job.id).where(Job.order_id == Item.order_id,
                        Job.provider == Item.provider, Job.status != 'ready'))
    lines = (select(Item.id).join(Order, Order.id == Item.order_id)
            .where(Order.payment == 'PAID', Order.cancelled.is_(False),
                   Order.fulfillment.in_(('UNFULFILLED', '')), Item.remaining > 0,
                   Item.reviewed.is_(False), ~dispatched,
                   ~Order.teeinblue_fulfillment.has(TeeinblueFulfillment.blocks_dispatch.is_(True))))
    if status == 'missing_mapping':
        return lines.where(~verified_mapping())
    if status == 'missing_files':
        return lines.where(missing_files())
    return lines


def needs_attention():
    return Order.jobs.any(Job.needs_attention.is_(True)) | (
        Order.cancelled.is_(False) & Order.teeinblue_fulfillment.has(
            TeeinblueFulfillment.blocks_dispatch.is_(True)
            & TeeinblueFulfillment.status.not_in(HANDLED_TIB_STATUSES)))


def queue_counts(db, scope=true()):
    return db.execute(select(
        func.count(Item.id).label('lines'), func.count(func.distinct(Item.order_id)).label('orders'),
        func.count(Item.id).filter(verified_mapping()).label('mapped'),
        func.count(Item.id).filter(missing_files()).label('missing_files'))
        .where(scope, Item.id.in_(review_lines()))).one()
