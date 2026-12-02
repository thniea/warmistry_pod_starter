"""Scheduled read-only synchronizer. NEVER creates production orders."""
import json,logging,os
import httpx
from collections import Counter
from .dashboard_sales import refresh_catalog
from datetime import datetime,timezone
from .db import initialize
from .shopify import sync_orders
from .airtable import sync_airtable,describe,AirtableError,Airtable,_tables
from .config import settings
from .workflows import poll_tracking
from .teeinblue import backfill_teeinblue_fulfillment, sync_teeinblue, TeeinblueSellerError
from .teeinblue_mcp import verify_product_catalog, verify_specific_product_base, TeeinblueMCPError
from .teeinblue_crosswalk import verify_campaign_variant, parse_shopify_campaign_sku
from .db import SessionLocal
from .models import Order,Item,Customer,State,TeeinblueFulfillment,DirectSku
from .ingestion import obj
from sqlalchemy import select

def _safe_value_shape(value):
    """Diagnostic structural types only. Never log record values."""
    if isinstance(value,str):
        try:
            parsed=json.loads(value)
            if isinstance(parsed,(dict,list)):return _safe_value_shape(parsed)
        except (TypeError,ValueError):pass
        return {'kind':'text','multiline':('\n' in value),
                'possible_design_reference':any(key in value.lower() for key in ('_tib_design_link','design_url','artwork_url'))}
    if isinstance(value,list):
        sample=next((v for v in value if v is not None),None)
        data={'kind':'list','nonempty':bool(value)}
        if isinstance(sample,dict):data['item_keys']=sorted(str(x)[:80] for x in sample.keys())[:35]
        else:data['item_type']=type(sample).__name__ if sample is not None else 'empty'
        return data
    if isinstance(value,dict):
        return {'kind':'object','keys':sorted(str(x)[:80] for x in value.keys())[:35]}
    return {'kind':type(value).__name__}

def airtable_sample_shapes():
    """Inspect up to 3 Airtable records per table but return no values."""
    from .config import settings as cfg
    api=Airtable()
    targets={'orders':['Shipping Address','Line Items'],
             'items':['Image Preview','Product ID'],
             'customers':['Default Address'],
             'products':['Product Type']}
    try:
        tables=_tables(api.schema())
        out={}
        for kind,columns in targets.items():
            if kind not in tables:continue
            table=tables[kind]
            page=api._get(cfg.airtable_base_id+'/'+table['id'],{'pageSize':3})
            records=page.get('records') or []
            out[kind]={}
            for column in columns:
                value=next((r.get('fields',{}).get(column) for r in records
                            if r.get('fields',{}).get(column) is not None),None)
                out[kind][column]=_safe_value_shape(value)
        return out
    finally:
        api.close()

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
        sku_rows=db.scalars(select(DirectSku)).all()
        mapped={row.shopify_sku for row in sku_rows}
        return {
            'orders':len(orders),'items':len(items),'customers':len(customers),
            'mapping_drafts':sum(not row.confirmed for row in sku_rows),
            'approved_direct_skus':sum(bool(row.confirmed) for row in sku_rows),
            'order_skus_without_draft':len({item.sku for item in items if item.sku}-mapped),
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
    logging.getLogger('httpx').setLevel(logging.WARNING)
    initialize()
    data={'imported':0,'tracking':{},'errors':[]}
    try:
        with SessionLocal.begin() as db, httpx.Client(timeout=12) as http:
            refresh_catalog(db, http)
    except Exception as exc:
        data['errors'].append('storefront_catalog:' + type(exc).__name__)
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
    if settings.order_source=='airtable':
        try:
            with SessionLocal() as db:
                initial_backfill = db.get(State, 'teeinblue_fulfillment_backfilled') is None
                needs_bulk = initial_backfill and db.get(State, 'teeinblue_fulfillment_bulk_scanned') is None
                needs_tracking_detail = (not initial_backfill
                    and db.get(State, 'teeinblue_tracking_details_scanned') is None)
            if needs_bulk:
                try:
                    data['teeinblue'] = backfill_teeinblue_fulfillment()
                except TeeinblueSellerError as exc:
                    # Leave the stable per-order cursor for recovery if the list
                    # endpoint isn't available for this merchant's read token.
                    data['teeinblue'] = {'status':str(exc)[:80]}
                with SessionLocal.begin() as db:
                    db.add(State(key='teeinblue_fulfillment_bulk_scanned',
                                 value=datetime.now(timezone.utc).isoformat()))
            elif needs_tracking_detail:
                data['teeinblue'] = sync_teeinblue(max_orders=500, initial_backfill=True,
                                                  missing_lines_only=True)
            else:
                data['teeinblue'] = sync_teeinblue(
                    max_orders=25, initial_backfill=initial_backfill)
            summary=data['teeinblue']
            safe={key:summary[key] for key in ('status','checked','matched',
                  'design_items','addresses_seen','not_found','unmatched',
                  'fulfillment_updated','tracking_lines','scan_complete','remaining') if key in summary}
            safe['timestamp']=datetime.now(timezone.utc).isoformat()
            with SessionLocal.begin() as db:
                state=db.get(State,'teeinblue_last_sync')
                if state is None:db.add(State(key='teeinblue_last_sync',value=json.dumps(safe)))
                else:state.value=json.dumps(safe)
                if initial_backfill and summary.get('scan_complete'):
                    db.add(State(key='teeinblue_fulfillment_backfilled',value=safe['timestamp']))
                if needs_tracking_detail and summary.get('scan_complete'):
                    db.add(State(key='teeinblue_tracking_details_scanned',value=safe['timestamp']))
                observations = db.scalars(select(TeeinblueFulfillment)).all()
                data['teeinblue_coverage'] = {
                    'orders': len(observations),
                    'statuses': dict(Counter(row.status for row in observations)),
                    'blocked_orders': sum(row.blocks_dispatch for row in observations),
                    'orders_with_line_details': sum(row.lines_json != '{}' for row in observations),
                    'tracking_lines': sum(sum(bool(line.get('tracking'))
                        for line in obj(row.lines_json, {}).values()) for row in observations),
                }
        except TeeinblueSellerError as exc:
            # Exception strings are internal fixed categories, not vendor responses.
            data['teeinblue']={'status':str(exc)[:80]}
        except Exception as exc:
            data['teeinblue']={'status':'error_'+type(exc).__name__}
    # MCP token can access write actions, but this worker's MCP client permits
    # only a handful of read-only catalog tools. Check at most once per hour.
    if settings.order_source=='airtable':
        if settings.teeinblue_mcp_token and settings.teeinblue_mcp_url:
            now=datetime.now(timezone.utc)
            with SessionLocal() as db:
                state=db.get(State,'teeinblue_mcp_last_check')
                prior=json.loads(state.value) if state else {}
            stamp=prior.get('checked_at') if isinstance(prior,dict) else None
            try:
                elapsed=(now-datetime.fromisoformat(stamp)).total_seconds() if stamp else 999999
            except (ValueError,TypeError):
                elapsed=999999
            if elapsed >= 3600 or os.getenv('TEEINBLUE_MCP_FORCE_CHECK','').lower()=='true':
                try:
                    result=verify_product_catalog()
                except TeeinblueMCPError as exc:
                    result={'status':str(exc)[:100], 'tools':{}}
                except Exception as exc:
                    result={'status':'mcp_unexpected_'+type(exc).__name__, 'tools':{}}
                result['checked_at']=now.isoformat()
                with SessionLocal.begin() as db:
                    state=db.get(State,'teeinblue_mcp_last_check')
                    if state is None:db.add(State(key='teeinblue_mcp_last_check',value=json.dumps(result)))
                    else:state.value=json.dumps(result)
                data['teeinblue_mcp']={'status':result.get('status'),
                     'read_tools_available':len(result.get('tools',{})),
                     'catalog_list':(result.get('list_products') or {}).get('status')}
                prior=result
            # Schema-only diagnostics: field and argument names, never product data.
            if (os.getenv('TEEINBLUE_MCP_SCHEMA_DIAGNOSTICS','').lower()=='true'
                    and isinstance(prior,dict) and prior.get('status')=='tools_discovered'):
                data['teeinblue_mcp_schema']={
                    'tools':prior.get('tools') or {},
                    'catalog_shape':(prior.get('list_products') or {}).get('shape') or {},
                    'catalog_status':(prior.get('list_products') or {}).get('status'),
                    'product_detail':prior.get('get_product') or {},
                    'variant_detail':prior.get('product_variants') or {},
                    'printareas':prior.get('product_printareas') or {}
                }
        else:
            data['teeinblue_mcp']={'status':'missing_mcp_access_token'
                if not settings.teeinblue_mcp_token else 'missing_mcp_endpoint'}
    # Opt-in targeted Product Base review. One MCP read per product ID; do not
    # map providers or emit private product field values into application logs.
    target=os.getenv('TEEINBLUE_MCP_VERIFY_PRODUCT_ID','').strip()
    if (settings.order_source=='airtable' and target
            and settings.teeinblue_mcp_token and settings.teeinblue_mcp_url):
        with SessionLocal() as db:
            previous=db.get(State,'teeinblue_mcp_target')
            old_report=json.loads(previous.value) if previous else {}
        if str(old_report.get('product_id') or '')!=target:
            try:
                report=verify_specific_product_base(target)
            except TeeinblueMCPError as exc:
                report={'product_id':target,'status':str(exc)[:100]}
            except Exception as exc:
                report={'product_id':target,'status':'unexpected_'+type(exc).__name__}
            report['checked_at']=datetime.now(timezone.utc).isoformat()
            with SessionLocal.begin() as db:
                row=db.get(State,'teeinblue_mcp_target')
                if row is None:db.add(State(key='teeinblue_mcp_target',value=json.dumps(report)))
                else:row.value=json.dumps(report)
            data['teeinblue_mcp_target']=report
    # Exact SKU audit for this merchant-supplied Product Base. Counts only, no PII.
    if settings.order_source=='airtable' and target=='384278':
        with SessionLocal() as db:
            matches=db.execute(select(Item.order_id).where(Item.sku=='10078321')).all()
        data['teeinblue_mcp_order_sku_audit']={
            'product_base_id':384278,'sku':'10078321',
            'matching_order_items':len(matches),
            'distinct_orders':len({row[0] for row in matches})
        }
    # Human-supplied Round Ceramic case. Once-only read-only crosswalk audit;
    # no supplier or manual mapping records are modified.
    if (settings.order_source=='airtable'
            and os.getenv('TEEINBLUE_CROSSWALK_AUDIT','').lower()=='true'):
        case_sku='4nv_1020387_9340039'
        with SessionLocal() as db:
            all_items=db.execute(select(Item.sku,Item.order_id)).all()
            named_orders=db.execute(select(Order.id).where(Order.name.ilike('%WIT1385%'))).all()
            state=db.get(State,'teeinblue_round_ceramic_crosswalk')
            previous=json.loads(state.value) if state else {}
        audit={
           'case':'Round Ceramic two-sided',
           'campaign_id':'1020387',
           'tib_variant_id':'9340039',
           'fulfilled_sku':'10017849',
           'shopify_sku_matches':sum(str(sku or '').strip()==case_sku for sku,_ in all_items),
           'variant_suffix_matches':sum(
                (parse_shopify_campaign_sku(sku) or {}).get('tib_variant_id')=='9340039'
                for sku,_ in all_items),
           'order_wit1385_found':bool(named_orders),
           'order_wit1385_count':len(named_orders)
        }
        try:
            result=verify_campaign_variant(
                title='Round Ceramic',campaign_sku=case_sku,
                fulfilled_sku='10017849',
                expected_areas={
                   'artwork_front':{'id':1086348,'width':898,'height':898},
                   'artwork_back':{'id':1086349,'width':898,'height':898}})
            audit['mcp_validation']=result
        except TeeinblueMCPError as exc:
            audit['mcp_validation']={'status':str(exc)[:100]}
        except Exception as exc:
            audit['mcp_validation']={'status':'unexpected_'+type(exc).__name__}
        audit['checked_at']=datetime.now(timezone.utc).isoformat()
        with SessionLocal.begin() as db:
            old=db.get(State,'teeinblue_round_ceramic_crosswalk')
            if old is None:db.add(State(key='teeinblue_round_ceramic_crosswalk',value=json.dumps(audit)))
            else:old.value=json.dumps(audit)
        data['teeinblue_round_ceramic_crosswalk']=audit
    try:
        from .assisted_mapping import refresh_draft_bases
        data['mapping_sources']=refresh_draft_bases()
    except Exception as exc:
        data['errors'].append('mapping_sources:'+type(exc).__name__)
    if settings.order_source == 'airtable' and settings.dreamship_token:
        from .shipment_evidence import refresh_delivery_exceptions
        try:
            with httpx.Client(timeout=12) as http:
                data['delivery_exceptions'] = refresh_delivery_exceptions(http)
        except Exception as exc:
            data['errors'].append('delivery_exceptions:' + type(exc).__name__)
    try:
        available={'printway':bool(settings.printway_token),'dreamship':bool(settings.dreamship_token),'merchize':bool(settings.merchize_base and settings.merchize_token),'printify':bool(settings.printify_token and settings.printify_shop_id)}
        data['tracking']=poll_tracking(max_jobs=300,providers=[p for p,enabled in available.items() if enabled],time_limit=180)
        from .performance_history import backfill
        data['supplier_history'] = backfill([p for p,enabled in available.items() if enabled])
        tracking_report={'checked':data['tracking']['checked'],'errors':len(data['tracking']['errors']),
                         'checked_at':datetime.now(timezone.utc).isoformat(),
                         'printway_configured':bool(settings.printway_token),
                         'dreamship_configured':bool(settings.dreamship_token),
                         'merchize_configured':available['merchize'], 'printify_configured':available['printify']}
        data['tracking_configured']={name:tracking_report[name+'_configured'] for name in available}
        with SessionLocal.begin() as db:
            db.merge(State(key='supplier_tracking_last_poll',value=json.dumps(tracking_report)))
    except Exception as exc:data['errors'].append('poll:'+type(exc).__name__)
    if settings.order_source=='airtable':
        try:
            coverage=coverage_summary()
            data['coverage']=coverage
            if (os.getenv('AIRTABLE_SCHEMA_DIAGNOSTICS','').lower()=='true'
                    and settings.airtable_token and settings.airtable_base_id):
                schema=describe()
                data['schema_fields']={
                    kind:{'fields':table.get('fields',[])[:100],
                          'mapped':table.get('mapped',{})}
                    for kind,table in schema.get('tables',{}).items()
                }
                data['sample_shapes']=airtable_sample_shapes()
                # Column labels ONLY; never customer or order record values.
        except Exception as exc:
            data['coverage_error']=type(exc).__name__
    print(json.dumps(data,ensure_ascii=False))

if __name__=='__main__':main()
