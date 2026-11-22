"""Scheduled read-only synchronizer. NEVER creates production orders."""
import json,logging
from .db import initialize
from .shopify import sync_orders
from .airtable import sync_airtable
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
            data['errors'].append('airtable:'+type(exc).__name__)
    else:
        try:data['imported']=sync_orders(max_pages=10)
        except Exception as exc:data['errors'].append('shopify:'+type(exc).__name__)
    try:data['tracking']=poll_tracking(max_jobs=300)
    except Exception as exc:data['errors'].append('poll:'+str(exc)[:200])
    print(json.dumps(data,ensure_ascii=False))

if __name__=='__main__':main()
