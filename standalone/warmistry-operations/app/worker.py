"""Scheduled read-only synchronizer. NEVER creates production orders."""
import json,logging
from .db import initialize
from .shopify import sync_orders
from .airtable import sync_airtable,describe,AirtableError
from .config import settings
from .workflows import poll_tracking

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
    print(json.dumps(data,ensure_ascii=False))

if __name__=='__main__':main()
