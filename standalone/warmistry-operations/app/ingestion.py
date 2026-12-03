"""Normalize Shopify orders and optional Teeinblue enrichment without erasing reviews."""
from __future__ import annotations
import hashlib,json,re
from datetime import datetime,timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from .staff_metrics import record_rework
from .source_routing import catalog_names, get_routes, source_for, assign_source, observed_providers
from .models import Customer,Order,Item,Mapping,Job,Activity

PROVIDERS={'printify','printway','dreamship','merchize'}

def j(v): return json.dumps(v,ensure_ascii=False,default=str,sort_keys=True)
def obj(s, fallback=None):
    try:return json.loads(s)
    except (ValueError,TypeError):return fallback if fallback is not None else {}
TIB_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'


def customization_uuid(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(TIB_UUID, value, re.I) else ''


def shipping_phone(address, *, recipient_only=False):
    """Recipient first, then the contact supplied with this particular order."""
    keys = ('phone','phone_number','phoneNumber','shipping_phone')
    if not recipient_only:
        keys += ('order_contact_phone',)
    for key in keys:
        value = address.get(key)
        if isinstance(value,str) and value.strip() and any(c.isdigit() for c in value):
            return value.strip()
    return ''


def reviewed_shipping(address):
    """Compare what will be sent. Phone source metadata is internal."""
    values = {k:v for k,v in address.items() if k not in (
        'phone','phone_number','phoneNumber','shipping_phone','order_contact_phone','phone_source')}
    return {**values,'phone':shipping_phone(address)}


def recipient_name(address):
    name = address.get('name') or ' '.join(filter(None, (
        address.get('firstName') or address.get('first_name'), address.get('lastName') or address.get('last_name'))))
    return ' '.join(name.casefold().split())


def parse_date(text):
    if not text:return datetime.now(timezone.utc)
    if isinstance(text,datetime):return text
    return datetime.fromisoformat(text.replace('Z','+00:00'))
def norm_name(s):return str(s or '').strip().lower()
def safe_http_url(s):
    if not isinstance(s,str):return ''
    from urllib.parse import urlparse
    v=s.strip()
    p=urlparse(v)
    if p.scheme != 'https' or not p.hostname or p.username or p.password:return ''
    if p.hostname.lower() in ('localhost','127.0.0.1','0.0.0.0') or p.hostname.endswith('.local'):return ''
    return v[:2000]

def extract_designs(props,attrs=None):
    """Extract Teeinblue rendered design URLs from Shopify properties or noteAttributes.
    Sort by key; do not fetch untrusted URLs at ingestion time.
    """
    rows=props or []
    if attrs:rows=[*rows,*attrs]
    result=[]
    for p in rows:
        key=str(p.get('name') or p.get('key') or '').strip()
        val=p.get('value')
        if not isinstance(val,str):continue
        if re.match(r'^_?tib_design_link(?:_\d+)?$',key,re.I) or ('teeinblue' in key.lower() and 'design' in key.lower()):
            val=safe_http_url(val)
            if val and not any(r['url']==val for r in result):result.append({'key':key,'url':val})
    return sorted(result,key=lambda x:x['key'])

def get_properties(raw):
    return raw.get('customAttributes') or raw.get('properties') or []

def record_order(db:Session, raw:dict, source='shopify') -> Order:
    """Upsert single Shopify GraphQL order. Relies on outer transaction.
    Never overwrite local QA, manual mapping, immutable supplier snapshots.
    """
    sid=str(raw.get('id') or '')
    if not sid:raise ValueError('Missing Shopify order id')
    existing=db.scalar(select(Order).where(Order.shopify_id==sid).with_for_update())
    source_updated=parse_date(raw.get('updatedAt') or raw.get('updated_at'))
    if existing and existing.source_updated and source_updated.replace(tzinfo=None) < existing.source_updated.replace(tzinfo=None):
        return existing
    customer_raw=raw.get('customer') or {}
    cid=str(customer_raw.get('id') or '')
    em=customer_raw.get('email') or (customer_raw.get('defaultEmailAddress') or {}).get('emailAddress') or raw.get('email') or ''
    name=customer_raw.get('displayName') or f"{customer_raw.get('first_name','')} {customer_raw.get('last_name','')}".strip()
    buyer_name = norm_name(name)
    tel=customer_raw.get('phone') or (customer_raw.get('defaultPhoneNumber') or {}).get('phoneNumber') or ''
    address=raw.get('shippingAddress') or raw.get('shipping_address') or {}
    name=name or address.get('name') or ' '.join(filter(None,(address.get('first_name'),address.get('last_name'))))
    customer=db.scalar(select(Customer).where(Customer.shopify_id==cid)) if cid else None
    previous=db.get(Customer,existing.customer_id) if existing and existing.customer_id else None
    if not customer and previous and (not cid or (previous.shopify_id or '').startswith('guest-order:')):
        customer=previous
        if cid:customer.shopify_id=cid
    if not customer and (cid or name or em or tel or address):
        # A guest ID is scoped to this order. Names and shared emails cannot merge two buyers.
        key=cid or 'guest-order:'+hashlib.sha256(sid.encode()).hexdigest()
        customer=Customer(shopify_id=key)
        db.add(customer)
        db.flush()
    if customer:
        customer.name=name or customer.name or 'Customer'
        customer.email=em or customer.email
        customer.phone=tel or address.get('phone') or customer.phone
        old_customer=obj(customer.address_json,{})
        complete=('address1','city','zip','countryCodeV2')
        preserve_seller_customer_address=(source=='airtable'
            and isinstance(old_customer,dict)
            and all(old_customer.get(k) for k in complete)
            and not all(address.get(k) for k in complete))
        if address and not preserve_seller_customer_address:
            customer.address_json=j(address)
    amount= ((raw.get('currentTotalPriceSet') or {}).get('shopMoney') or {}).get('amount') or raw.get('total_price') or '0'
    currency= ((raw.get('currentTotalPriceSet') or {}).get('shopMoney') or {}).get('currencyCode') or raw.get('currency') or 'USD'
    props=raw.get('customAttributes') or raw.get('note_attributes') or []
    if not existing:
        existing=Order(shopify_id=sid,name=raw.get('name') or raw.get('order_number') or sid,source_updated=source_updated)
        db.add(existing);db.flush()
    shipping_before=existing.shipping_json
    old_shipping=obj(shipping_before,{})
    if not isinstance(old_shipping,dict):old_shipping={}
    new_shipping=dict(address) if isinstance(address,dict) else {}
    if recipient := shipping_phone(new_shipping,recipient_only=True):
        new_shipping['phone'] = recipient
    required_shipping=('address1','city','zip','countryCodeV2')
    keep_seller_shipping=(source=='airtable' and existing.id is not None
         and all(old_shipping.get(k) for k in required_shipping)
         and not all(new_shipping.get(k) for k in required_shipping))
    existing.customer_id=customer.id if customer else None
    existing.customer_name=name or existing.customer_name or 'Customer';existing.customer_email=em or existing.customer_email or ''
    previous_payment = existing.payment
    existing.payment=str(raw.get('displayFinancialStatus') or raw.get('financial_status') or 'PENDING').upper()
    existing.fulfillment=str(raw.get('displayFulfillmentStatus') or raw.get('fulfillment_status') or 'UNFULFILLED').upper()
    existing.amount=str(amount);existing.currency=currency
    shipping = dict(old_shipping) if keep_seller_shipping else new_shipping
    # Sparse Airtable refreshes can omit the shipping phone previously read from Teeinblue.
    same_destination = (recipient_name(old_shipping) == recipient_name(new_shipping)
                        and bool(new_shipping.get('address1')) and all(
                            old_shipping.get(k,'') == new_shipping.get(k,'') for k in ('address1','address2','zip')))
    if same_destination and not shipping_phone(new_shipping,recipient_only=True):
        if source=='airtable' or old_shipping.get('phone_source')=='teeinblue':
            shipping.update({k:old_shipping[k] for k in ('phone','phone_source') if old_shipping.get(k)})
        if source=='airtable' and old_shipping.get('order_contact_phone'):
            shipping['order_contact_phone'] = old_shipping['order_contact_phone']
    if keep_seller_shipping and not shipping.get('phone') and recipient_name(old_shipping) == recipient_name(new_shipping):
        if recipient := shipping_phone(new_shipping):
            shipping['phone'] = recipient
    contact = raw.get('phone')
    if not contact and buyer_name and recipient_name(shipping)==buyer_name:
        contact = tel
    if contact and not shipping_phone(shipping,recipient_only=True):
        shipping['order_contact_phone'] = contact
    existing.shipping_json=j(shipping)
    existing.attrs_json=j(props)
    existing.note=raw.get('note') or '';existing.cancelled=bool(raw.get('cancelledAt') or raw.get('cancelled_at'))
    if source == 'airtable' and raw.get('airtable_shipment') is not None:
        from .shipment_evidence import capture_shipment
        capture_shipment(existing, **raw['airtable_shipment'])
    existing.source_updated=source_updated
    raw_items=(raw.get('lineItems') or {}).get('nodes') if isinstance(raw.get('lineItems'),dict) else raw.get('line_items',[])
    seen=set();address_changed=bool(shipping_before and reviewed_shipping(old_shipping)!=reviewed_shipping(shipping))
    material_change=address_changed
    routes = get_routes(db)
    observed = observed_providers(existing) if routes else {}
    protected = bool(routes and (existing.jobs or (existing.teeinblue_fulfillment and existing.teeinblue_fulfillment.blocks_dispatch)))
    for item_raw in raw_items or []:
        iid=str(item_raw.get('id') or '')
        if not iid:continue
        seen.add(iid)
        item=db.scalar(select(Item).where(Item.shopify_id==iid))
        if not item:item=Item(order_id=existing.id,shopify_id=iid);db.add(item)
        old_fp=item.review_signature or ''
        item.title=item_raw.get('title') or item_raw.get('name') or ''
        item.sku=item_raw.get('sku') or '';item.variant=item_raw.get('variantTitle') or item_raw.get('variant_title') or ''
        item.quantity=max(0,int(item_raw.get('currentQuantity',item_raw.get('quantity',1))))
        item.remaining=max(0,int(item_raw.get('unfulfilledQuantity',item_raw.get('fulfillable_quantity',item.quantity))))
        props_item=get_properties(item_raw)
        item.properties_json=j(props_item)
        designs=extract_designs(props_item,props)
        if designs:item.designs_json=j(designs)
        previews=[safe_http_url(p.get('value','')) for p in props_item if 'preview' in str(p.get('key',p.get('name',''))).lower()]
        if previews:item.preview_url=next((v for v in previews if v),'')
        # Teeinblue provider in Shopify properties is advisory; mapping is authoritative.
        for p in props_item:
            k=str(p.get('key') or p.get('name') or '').lower()
            if k in ('_tib_provider','_tib_fulfillment_provider','fulfillment_provider'):
                item.provider_hint=str(p.get('value') or '')[:100]
        route = source_for(routes, item.sku)
        observed_provider = observed.get(item.id, '')
        if route or observed_provider:
            assign_source(db, item, route, observed_provider, protected)
        mapped=db.get(Mapping,item.sku) if item.sku else None
        if mapped and mapped.provider not in PROVIDERS and item.provider_hint:
            hint = item.provider_hint.strip().lower()
            item.provider_hint = catalog_names(db).get(hint, hint)
        source_allows = not route or (not route.get('changed') and mapped and item.provider_hint == mapped.provider)
        if mapped and mapped.provider not in PROVIDERS and item.provider_hint:
            source_allows = source_allows and item.provider_hint.strip().lower() == mapped.provider
        if mapped and mapped.provider == 'printify':
            # This shop routes only variants verified against its own product and catalog.
            source_allows = bool(route and not route.get('changed') and item.provider == 'printify'
                                 and item.variant_id == mapped.variant_id and item.blueprint_id == mapped.blueprint_id
                                 and item.print_provider_id == mapped.print_provider_id)
        if mapped and source_allows and not protected and not item.reviewed and (not item.provider or item.provider==mapped.provider):
            for field in ('provider','catalog_id','product_id','variant_id','blueprint_id','print_provider_id','printarea_key','maker_location','product_location'):
                if not getattr(item,field) or field=='provider':setattr(item,field,getattr(mapped,field))
        fp=signature(item)
        if address_changed or (old_fp and old_fp!=fp):
            record_rework(db, item)
            item.reviewed=False;item.review_signature=''
        elif not old_fp:item.reviewed=False
        if (old_fp and old_fp!=fp):material_change=True
    # Shopify can remove order lines after an edit; never discard a line from an already dispatched order.
    if raw_items is not None:
        for old in db.scalars(select(Item).where(Item.order_id==existing.id)).all():
            if old.shopify_id not in seen and old.shopify_id:
                old.remaining=0;old.reviewed=False;material_change=True
    from .dashboard_sales import record_sale
    record_sale(db, existing, raw, raw_items)
    from .customer_payments import capture_payment
    capture_payment(db, existing, raw, source, previous_payment)
    if existing.cancelled:material_change=True
    if material_change:
        for job in db.scalars(select(Job).where(Job.order_id==existing.id)).all():
            if job.status!='ready':job.needs_attention=True;job.last_error='Shopify changed after release: reconcile supplier order manually.'
    from .fulfillment_times import import_promise
    import_promise(db, existing.id, raw, source)
    db.flush()
    return existing

def customer_fields(raw):
    if isinstance(raw, dict):
        raw = [{'key': k, 'value': v} for k, v in raw.items()]
    fields = []
    for prop in raw if isinstance(raw, list) else []:
        if not isinstance(prop, dict):
            continue
        key = str(prop.get('key') or prop.get('name') or '').strip()
        value = prop.get('value')
        if (not key or key.startswith('_') or key.casefold() in
                ('airtable image preview', 'customization id', 'customization_id', 'preview', 'preview image',
                 'fulfillment_provider') or not isinstance(value, (str, int, float))):
            continue
        field = {'key': key[:250], 'value': str(value).strip()[:3000]}
        if field['value'] and field not in fields:
            fields.append(field)
    return fields


def observed_fields(item):
    evidence = item.order.teeinblue_fulfillment if item.order else None
    if not evidence or not item.id:
        return []
    return [field for line in obj(evidence.lines_json, {}).values()
            if line.get('item_id') == item.id for field in line.get('customer_fields', [])]


def signature(item:Item) -> str:
    # Airtable rotates attachment preview links. They are not production artwork.
    properties=[p for p in obj(item.properties_json,[]) if not isinstance(p,dict)
                or (p.get('key') or p.get('name')) != 'Airtable Image Preview']
    blob=j({'title':item.title,'sku':item.sku,'quantity':item.quantity,'remaining':item.remaining,
            'personalization':properties,'designs':obj(item.designs_json,[]),
            'artwork_overrides':sorted((o.area,o.sha256,o.object_key) for o in item.artwork_overrides),
            'provider':item.provider,'catalog':item.catalog_id,'product':item.product_id,'variant':item.variant_id,
            'blueprint':item.blueprint_id,'maker':item.print_provider_id,'area':item.printarea_key,
            'maker_location':item.maker_location,'product_location':item.product_location})
    extra = observed_fields(item)
    if extra:
        blob += j(extra)
    return hashlib.sha256(blob.encode()).hexdigest()

def review_form_signature(item:Item) -> str:
    # Staff confirm both the visible artwork and the address from this page.
    return hashlib.sha256(j([signature(item), obj(item.order.shipping_json), observed_fields(item)]).encode()).hexdigest()


def enrich_teeinblue(db:Session, order:Order, data:dict):
    """Merge only explicitly returned fields from a Teeinblue seller order API.
    Do not assume keys from the unrelated *print partner* API schema.
    """
    entries=data.get('items') or data.get('order_items') or data.get('line_items') or []
    for entry in entries:
        iid=str(entry.get('shopify_line_item_id') or entry.get('line_item_id') or '')
        matched=next((x for x in order.items if x.shopify_id.endswith('/'+iid) or x.shopify_id==iid),None)
        if not matched:continue
        links=entry.get('design_urls') or entry.get('order_design_urls') or entry.get('designs') or []
        if isinstance(links,str):links=[links]
        found=[]
        for x in links:
            link=safe_http_url(x if isinstance(x,str) else x.get('url',''))
            if link:found.append({'key':(x.get('key','front') if isinstance(x,dict) else 'front'),'url':link})
        if found and j(found)!=matched.designs_json:
            record_rework(db, matched)
            matched.designs_json=j(found);matched.reviewed=False;matched.review_signature=''
        raw_provider=str(entry.get('fulfillment_provider') or entry.get('provider') or '').lower()
        if raw_provider:matched.provider_hint=raw_provider[:100]
        # Provider must still be mapped or explicitly assigned by a staff member.
    db.flush()
