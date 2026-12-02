from __future__ import annotations
from datetime import date, datetime, timezone
from decimal import Decimal
from sqlalchemy import JSON, Date, Numeric, String, Integer, Boolean, DateTime, ForeignKey, Text, UniqueConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base

def utcnow(): return datetime.now(timezone.utc)
class User(Base):
    __tablename__='users'
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    email: Mapped[str]=mapped_column(String(254),unique=True,index=True)
    name: Mapped[str]=mapped_column(String(150),default='')
    password_hash: Mapped[str]=mapped_column(Text)
    role: Mapped[str]=mapped_column(String(20),default='staff')
    active: Mapped[bool]=mapped_column(Boolean,default=True)
class Customer(Base):
    __tablename__='customers'
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    shopify_id: Mapped[str|None]=mapped_column(String(120),unique=True,nullable=True)
    email: Mapped[str]=mapped_column(String(254),default='',index=True)
    name: Mapped[str]=mapped_column(String(200),default='')
    phone: Mapped[str]=mapped_column(String(100),default='')
    address_json: Mapped[str]=mapped_column(Text,default='{}')
    notes: Mapped[str]=mapped_column(Text,default='')
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
class Order(Base):
    __tablename__='orders'
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    shopify_id: Mapped[str]=mapped_column(String(120),unique=True,index=True)
    name: Mapped[str]=mapped_column(String(80))
    customer_id: Mapped[int|None]=mapped_column(ForeignKey('customers.id'),nullable=True)
    customer_name: Mapped[str]=mapped_column(String(200),default='')
    customer_email: Mapped[str]=mapped_column(String(254),default='')
    payment: Mapped[str]=mapped_column(String(50),default='PENDING')
    fulfillment: Mapped[str]=mapped_column(String(50),default='UNFULFILLED')
    amount: Mapped[str]=mapped_column(String(50),default='0')
    currency: Mapped[str]=mapped_column(String(5),default='USD')
    shipping_json: Mapped[str]=mapped_column(Text,default='{}')
    attrs_json: Mapped[str]=mapped_column(Text,default='[]')
    note: Mapped[str]=mapped_column(Text,default='')
    internal_note: Mapped[str]=mapped_column(Text,default='')
    cancelled: Mapped[bool]=mapped_column(Boolean,default=False)
    source_updated: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    items: Mapped[list[Item]]=relationship('Item',back_populates='order',cascade='all,delete-orphan',order_by='Item.id')
    jobs: Mapped[list[Job]]=relationship('Job',back_populates='order',cascade='all,delete-orphan',order_by='Job.id')
    teeinblue_fulfillment: Mapped[TeeinblueFulfillment | None]=relationship(
        'TeeinblueFulfillment', cascade='all,delete-orphan', lazy='selectin')

    airtable_shipment: Mapped[AirtableShipment | None] = relationship(
        cascade='all,delete-orphan', lazy='selectin')

    @property
    def dispatch_reference(self):
        """Use the Shopify display name. Imports can fall back to a source record ID."""
        name = (self.name or '').strip()
        source = self.shopify_id or ''
        if (not name or not name.isprintable() or name.startswith(('gid://','airtable:'))
                or name in (source, source.removeprefix('gid://shopify/Order/'), source.removeprefix('airtable:order:'))):
            return ''
        return name


class AirtableShipment(Base):
    __tablename__ = 'airtable_shipments'
    order_id: Mapped[int] = mapped_column(ForeignKey('orders.id', ondelete='CASCADE'), primary_key=True)
    status: Mapped[str] = mapped_column(String(50))
    numbers: Mapped[list] = mapped_column(JSON, default=list)
    printer_delivered: Mapped[list] = mapped_column(JSON, default=list)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OrderCheckResult(Base):
    """Last read-only dispatch check; never authorizes sending an order."""
    __tablename__ = 'order_check_results'
    order_id: Mapped[int] = mapped_column(ForeignKey('orders.id', ondelete='CASCADE'), primary_key=True)
    version: Mapped[str] = mapped_column(String(64))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    issue: Mapped[str] = mapped_column(String(200), default='')


class OrderListSource(Base):
    """Source order timestamp and Shopify product identities used by the order list."""
    __tablename__ = 'order_list_sources'
    order_id: Mapped[int] = mapped_column(ForeignKey('orders.id', ondelete='CASCADE'), primary_key=True)
    placed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    product_ids: Mapped[str] = mapped_column(Text, default='{}')


class OrderSales(Base):
    """Reporting facts from the source order, independent of fulfillment edits."""
    __tablename__ = 'order_sales'
    order_id: Mapped[int] = mapped_column(ForeignKey('orders.id', ondelete='CASCADE'), primary_key=True)
    sale_day: Mapped[date | None] = mapped_column(Date, index=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    sold_items: Mapped[str] = mapped_column(Text, default='[]')


class TeeinblueFulfillment(Base):
    """Observed supplier activity for an order, separate from Warmistry dispatch jobs."""
    __tablename__='teeinblue_fulfillments'
    order_id: Mapped[int]=mapped_column(ForeignKey('orders.id'),primary_key=True)
    status: Mapped[str]=mapped_column(String(30),default='unknown',index=True)
    blocks_dispatch: Mapped[bool]=mapped_column(Boolean,default=False)
    lines_json: Mapped[str]=mapped_column(Text,default='{}')
    checked_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)

class Item(Base):
    __tablename__='order_items'
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    order_id: Mapped[int]=mapped_column(ForeignKey('orders.id'),index=True)
    shopify_id: Mapped[str]=mapped_column(String(160),unique=True)
    title: Mapped[str]=mapped_column(String(500),default='')
    sku: Mapped[str]=mapped_column(String(250),default='')
    variant: Mapped[str]=mapped_column(String(250),default='')
    quantity: Mapped[int]=mapped_column(Integer,default=1)
    remaining: Mapped[int]=mapped_column(Integer,default=1)
    properties_json: Mapped[str]=mapped_column(Text,default='[]')
    designs_json: Mapped[str]=mapped_column(Text,default='[]')
    preview_url: Mapped[str]=mapped_column(Text,default='')
    provider_hint: Mapped[str]=mapped_column(String(100),default='')
    provider: Mapped[str]=mapped_column(String(30),default='')
    catalog_id: Mapped[str]=mapped_column(String(150),default='')
    product_id: Mapped[str]=mapped_column(String(150),default='')
    variant_id: Mapped[str]=mapped_column(String(150),default='')
    blueprint_id: Mapped[str]=mapped_column(String(150),default='')
    print_provider_id: Mapped[str]=mapped_column(String(150),default='')
    printarea_key: Mapped[str]=mapped_column(String(80),default='front')
    maker_location: Mapped[str]=mapped_column(String(80),default='')
    product_location: Mapped[str]=mapped_column(String(80),default='')
    reviewed: Mapped[bool]=mapped_column(Boolean,default=False)
    review_signature: Mapped[str]=mapped_column(String(64),default='')
    reviewed_by: Mapped[int|None]=mapped_column(ForeignKey('users.id'),nullable=True)
    order: Mapped[Order]=relationship('Order',back_populates='items')
    artwork_overrides: Mapped[list[ArtworkOverride]]=relationship('ArtworkOverride',back_populates='item',cascade='all,delete-orphan',lazy='selectin')
class Mapping(Base):
    __tablename__='mappings'
    sku: Mapped[str]=mapped_column(String(250),primary_key=True)
    provider: Mapped[str]=mapped_column(String(30))
    catalog_id: Mapped[str]=mapped_column(String(150),default='')
    product_id: Mapped[str]=mapped_column(String(150),default='')
    variant_id: Mapped[str]=mapped_column(String(150),default='')
    blueprint_id: Mapped[str]=mapped_column(String(150),default='')
    print_provider_id: Mapped[str]=mapped_column(String(150),default='')
    printarea_key: Mapped[str]=mapped_column(String(80),default='front')
    maker_location: Mapped[str]=mapped_column(String(80),default='')
    product_location: Mapped[str]=mapped_column(String(80),default='')
class Job(Base):
    __tablename__='jobs'
    __table_args__=(UniqueConstraint('order_id','provider',name='uq_order_provider'),Index('ix_jobs_status','status'))
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    order_id: Mapped[int]=mapped_column(ForeignKey('orders.id'))
    provider: Mapped[str]=mapped_column(String(30))
    status: Mapped[str]=mapped_column(String(30),default='ready')
    external_ref: Mapped[str]=mapped_column(String(100),unique=True,index=True)
    remote_id: Mapped[str]=mapped_column(String(200),default='')
    submitted_snapshot: Mapped[str]=mapped_column(Text,default='')
    raw_status: Mapped[str]=mapped_column(String(100),default='')
    tracking_json: Mapped[str]=mapped_column(Text,default='[]')
    needs_attention: Mapped[bool]=mapped_column(Boolean,default=False)
    last_error: Mapped[str]=mapped_column(Text,default='')
    updated_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    order: Mapped[Order]=relationship('Order',back_populates='jobs')

    @staticmethod
    def reference_key(provider, reference):
        # The existing column is globally unique. Each supplier has its own reference namespace.
        return f'{provider}:{reference}'

    @property
    def supplier_reference(self):
        # Older submitted jobs already store the literal reference sent to the supplier.
        return self.external_ref.removeprefix(self.provider + ':')


class Event(Base):
    __tablename__='events'
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    key: Mapped[str]=mapped_column(String(200),unique=True,index=True)
    source: Mapped[str]=mapped_column(String(40))
    received_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
class Activity(Base):
    __tablename__='activities'
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    order_id: Mapped[int|None]=mapped_column(ForeignKey('orders.id'),nullable=True)
    actor: Mapped[str]=mapped_column(String(100),default='system')
    event: Mapped[str]=mapped_column(String(80))
    detail: Mapped[str]=mapped_column(Text,default='')
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
class State(Base):
    __tablename__='states'
    key: Mapped[str]=mapped_column(String(100),primary_key=True)
    value: Mapped[str]=mapped_column(Text,default='')


class DirectSku(Base):
    """Direct supplier SKU approval, separate from Teeinblue and Shopify identifiers.

    A new table is used so existing production tables do not require ALTER.
    """
    __tablename__='direct_supplier_skus'
    shopify_sku: Mapped[str]=mapped_column(String(250),primary_key=True)
    provider: Mapped[str]=mapped_column(String(30),default='')
    teeinblue_product_base_id: Mapped[str]=mapped_column(String(150),default='')
    teeinblue_variant_id: Mapped[str]=mapped_column(String(150),default='')
    fulfilled_sku: Mapped[str]=mapped_column(String(250),default='')
    fulfillment_catalog_id: Mapped[str]=mapped_column(String(150),default='')
    provider_variant_id: Mapped[str]=mapped_column(String(150),default='')
    printarea_keys_json: Mapped[str]=mapped_column(Text,default='[]')
    maker_location: Mapped[str]=mapped_column(String(80),default='')
    product_location: Mapped[str]=mapped_column(String(80),default='')
    confirmed: Mapped[bool]=mapped_column(Boolean,default=False)
    confirmed_by: Mapped[int|None]=mapped_column(ForeignKey('users.id'),nullable=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)

class ArtworkOverride(Base):
    """Per-printarea staff replacement; original Teeinblue designs_json stays untouched."""
    __tablename__ = 'artwork_overrides'
    __table_args__ = (UniqueConstraint('item_id', 'area', name='uq_artwork_item_area'),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey('order_items.id'), index=True)
    area: Mapped[str] = mapped_column(String(50))
    object_key: Mapped[str] = mapped_column(String(400), unique=True)
    mime: Mapped[str] = mapped_column(String(40))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(160), default='')
    created_by: Mapped[int | None] = mapped_column(ForeignKey('users.id'), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    item: Mapped[Item] = relationship('Item', back_populates='artwork_overrides')


class ArtworkFile(Base):
    """Private replacement bytes when there is no external object store."""
    __tablename__ = 'artwork_files'
    object_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    content: Mapped[bytes]


class CustomerEntry(Base):
    """Append-only staff notes and verified customer service events."""
    __tablename__ = 'customer_entries'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey('customers.id'), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey('orders.id'), nullable=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey('users.id'))
    actor_name: Mapped[str] = mapped_column(String(254))
    kind: Mapped[str] = mapped_column(String(32))
    body: Mapped[str] = mapped_column(Text)
    request_id: Mapped[str] = mapped_column(String(36), unique=True)
    resolves_id: Mapped[int | None] = mapped_column(ForeignKey('customer_entries.id'), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CustomerOrderPayment(Base):
    __tablename__ = 'customer_order_payments'
    order_id: Mapped[int] = mapped_column(ForeignKey('orders.id'), primary_key=True)
    net: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    currency: Mapped[str] = mapped_column(String(5), default='')
    test: Mapped[bool] = mapped_column(Boolean, default=False)
    source_updated: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AiArtwork(Base):
    __tablename__ = 'ai_artwork_drafts'
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(32), unique=True)
    item_id: Mapped[int] = mapped_column(ForeignKey('order_items.id'), index=True)
    area: Mapped[str] = mapped_column(String(50))
    created_by: Mapped[int] = mapped_column(ForeignKey('users.id'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(String(300), default='')
    geometry: Mapped[str] = mapped_column(String(10))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    dpi: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), default='')
    content: Mapped[bytes | None] = mapped_column(deferred=True)

    @property
    def file_key(self):
        return f'database/{self.id}.png'


class CatalogProvider(Base):
    __tablename__ = 'catalog_providers'
    key: Mapped[str] = mapped_column(String(30), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(8))
    connection: Mapped[str] = mapped_column(Text, default='')
    catalog: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FulfillmentTime(Base):
    """Original commitments and verified production or carrier events, stored in UTC."""
    __tablename__ = 'fulfillment_times'
    order_id: Mapped[int] = mapped_column(ForeignKey('orders.id', ondelete='CASCADE'), primary_key=True)
    provider: Mapped[str] = mapped_column(String(100), primary_key=True, default='')
    parcel: Mapped[str] = mapped_column(String(180), primary_key=True, default='')
    kind: Mapped[str] = mapped_column(String(24), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    zone: Mapped[str] = mapped_column(String(80), default='UTC')
    source: Mapped[str] = mapped_column(String(180))

class FulfillmentRoute(Base):
    """Confirmed shipping service used to compare like-for-like delivery history."""
    __tablename__ = 'fulfillment_routes'
    order_id: Mapped[int] = mapped_column(ForeignKey('orders.id', ondelete='CASCADE'), primary_key=True)
    provider: Mapped[str] = mapped_column(String(100), primary_key=True)
    service: Mapped[str] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(180))
