"""Scheduled read-only synchronizer. NEVER creates production orders."""
import json,logging
from .db import initialize
from .shopify import sync_orders
from .workflows import poll_tracking

def main():
    logging.basicConfig(level=logging.INFO)
    initialize()
    data={'imported':0,'tracking':{},'errors':[]}
    try:data['imported']=sync_orders(max_pages=10)
    except Exception as exc:data['errors'].append('shopify:'+str(exc)[:200])
    try:data['tracking']=poll_tracking(max_jobs=300)
    except Exception as exc:data['errors'].append('poll:'+str(exc)[:200])
    print(json.dumps(data,ensure_ascii=False))

if __name__=='__main__':main()
