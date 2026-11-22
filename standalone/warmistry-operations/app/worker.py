"""Scheduled read-only synchronizer. NEVER creates production orders."""
import json,logging
from .db import initialize
from .shopify import sync_orders
from .airtable import sync_airtable,describe,AirtableError
from .config import settings
from .workflows import poll_tracking
from .db import SessionLocal
from .models import Order,Item,Customer
from sqlalchemy import select

def coverage_summary():
    """Counts only; never returns addresses, names, contacts, file URLs, or other PII."""
    with SessionLocal() as db:
        orders=db.scalars(select(Order)).all()
        items=db.scalars(select(Item)).all()
        customers=db.scalars(select(Customer)).all()
        address_complete=0
        for o in orders:
            try:
                a=json.loads(o.shipping_json or '{}')
                if isinstance(a,dict) and a.get('address1') and a.get('city') and a.get('zip') and a.get('countryCodeV2'):
                    address_complete+=1
            except (ValueError,TypeError):pass
        with_art=0
        for item in items:
            try:
                if isinstance(json.loads(item.designs_json or '[]'),list) and len(json.loads(item.designs_json or '[]'))>0:
                    with_art+=1
            except (ValueError,TypeError):pass
        return {
            'orders':len(orders),'items':len(items),'customers':len(customers),
            'orders_with_customer_email':sum(bool(o.customer_email) for o in orders),
            'orders_with_complete_shipping':address_complete,
            'orders_paid':sum(o.payment=='PAID' for o in orders),
            'items_with_sku':sum(bool(i.sku) for i in items),
            'items_with_design_urls':with_art,
            'items_with_preview':sum(bool(i.preview_url) for i in items),
            'items_with_provider_hint':sum(bool(i.provider_hint) for i in items),
            'items_with_confirmed_provider':sum(bool(i.provider) for i in items),
            'items_with_variant_mapping':sum(bool(i.variant_id) for i in items),
            'items_reviewed':sum(bool(i.reviewed) for i in items)
        }

def main():
    logging.basicConfig(level=logging.INFO)
    initialize()
    data={'imported':0,'tracking':{},'errors':[]}
    if settings.order_source == 'airtable':
        try:
            result=sync_airtable(max_pages=100)
            data['imported']=result.get('orders',0)
            data['source']='airtable'
            data['sync_status']=result.get('status')
            data['skipped']=result.get('skipped',0)
            if result.get('status')=='ok':
                data['source_counts']=result.get('source_counts',{})
                data['unlinked_items']=result.get('unlinked_items',0)
        except Exception as exc:
            data['source']='airtable'
            data['sync_status']='failed'
            data['errors'].append('airtable:'+type(exc).__name__)
            # Publish categorized error and schema metadata, never record values.
            if isinstance(exc,AirtableError):
                reason=str(exc)
                known_prefixes=(
                    'Missing required Airtable Orders or Order items table',
                    'Missing mapped Airtable order ID',
                    'Missing mapped order-item relation',
                    'No orders have matched line items; import refused',
                    'No order items matched to orders; check Airtable linked fields',
                    'Airtable personal access token not configured',
                    'Airtable network error',
                    'Airtable rate limit exceeded',
                    'Airtable response is not JSON',
                    'AIRTABLE_FIELDS_JSON must be a JSON object',
                    'Table exceeds safe page limit; no partial sync performed'
                )
                if reason.startswith('Airtable HTTP '):
                    import re
                    match=re.match(r'^Airtable HTTP (\\d{3}): ([A-Z_]+)',reason)
                    data['airtable_reason']=(match.group(1)+':'+match.group(2)) if match else 'api_http_failure'
                else:
                    data['airtable_reason']=next((k for k in known_prefixes if reason.startswith(k)),'schema_or_mapping_error')
            try:
                schema=describe()
                data['schema_check']={'issues':schema.get('issues',[]),
                  'available_table_names':[table.get('name','') for table in schema.get('available_tables',[])],
                  'tables':{kind:{'found':table.get('found',False),
                                  'columns':table.get('fields',[])[:100],
                                  'mapped_keys':list(table.get('mapped',{}).keys())}
                            for kind,table in schema.get('tables',{}).items()}}
                # Field names only; NEVER send customer records, API keys or design URLs to logs.
            except Exception as diag:
                data['schema_check']={'error_type':type(diag).__name__}
    else:
        try:data['imported']=sync_orders(max_pages=10)
        except Exception as exc:data['errors'].append('shopify:'+type(exc).__name__)
    try:data['tracking']=poll_tracking(max_jobs=300)
    except Exception as exc:data['errors'].append('poll:'+str(exc)[:200])
    if settings.order_source=='airtable':
        try:
            coverage=coverage_summary()
            data['coverage']=coverage
            if settings.airtable_token and settings.airtable_base_id and (
                    not coverage['items_with_design_urls'] or
                    not coverage['orders_with_complete_shipping'] or
                    not coverage['items_with_provider_hint']):
                schema=describe()
                data['schema_fields']={
                    kind:{'fields':table.get('fields',[])[:100],
                          'mapped':table.get('mapped',{})}
                    for kind,table in schema.get('tables',{}).items()
                }
                # Column labels ONLY; never customer or order record values.
        except Exception as exc:
            data['coverage_error']=type(exc).__name__
    print(json.dumps(data,ensure_ascii=False))

if __name__=='__main__':main()
