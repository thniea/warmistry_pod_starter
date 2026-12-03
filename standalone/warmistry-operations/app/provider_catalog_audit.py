"""One-time read-only catalog / mapping readiness audit.

Emits only status, presence of catalog structural fields, and aggregate mapping
counts, never API keys, customer data, design URLs or complete catalog payload.
No POST requests and no dispatch.
"""
import json
import logging
import os
import httpx
from sqlalchemy import select, func
from .db import SessionLocal
from .models import Mapping, DirectSku, Item

logger = logging.getLogger("warmistry.catalog_readonly")

def _get(client,provider,url,headers,params):
    try:
        r=client.get(url,headers=headers,params=params)
        if r.status_code!=200:
            logger.warning("CATALOG_READONLY provider=%s http=%s result=HTTP_ERROR",provider,r.status_code)
            return
        value=r.json()
        if not isinstance(value,(dict,list)):
            logger.warning("CATALOG_READONLY provider=%s http=200 result=JSON_UNEXPECTED",provider)
            return
        root=list(value.keys())[:30] if isinstance(value,dict) else []
        rows=value if isinstance(value,list) else next(
            (value[k] for k in ("results","data","products","items") if isinstance(value.get(k),list)),[])
        first=rows[0] if rows and isinstance(rows[0],dict) else {}
        keys=[k for k in ("id","sku","name","variants","item_variants","print_areas",
                          "item_sku","variant_id","product_code","product_variants","made_in_location")
              if k in first]
        logger.warning("CATALOG_READONLY provider=%s http=200 root_keys=%s count_first_page=%s item_fields=%s",
                       provider,",".join(str(x) for x in root),len(rows),",".join(keys))
    except (httpx.HTTPError,ValueError,TypeError):
        logger.warning("CATALOG_READONLY provider=%s result=GET_OR_PARSE_ERROR",provider)

def run_readonly_catalog_audit():
    if os.getenv("READONLY_CATALOG_AUDIT_ON_BOOT","").lower()!="yes":return
    with SessionLocal() as db:
        for provider in ("printway","dreamship"):
            verified=int(db.scalar(select(func.count()).select_from(DirectSku).where(
                DirectSku.provider==provider,DirectSku.confirmed.is_(True))) or 0)
            mapped=int(db.scalar(select(func.count()).select_from(Mapping).where(
                Mapping.provider==provider)) or 0)
            assigned=int(db.scalar(select(func.count()).select_from(Item).where(
                Item.provider==provider,Item.remaining>0)) or 0)
            logger.warning("CATALOG_MAPPING provider=%s verified_direct_skus=%s mapped_skus=%s active_order_items=%s",
                           provider,verified,mapped,assigned)
    with httpx.Client(timeout=15,follow_redirects=False) as client:
        key=os.getenv("DREAMSHIP_API_KEY","").strip()
        if key:
            _get(client,"dreamship","https://api.dreamship.com/v1/items/",
                 {"Authorization":"Bearer "+key,"Accept":"application/json"},{"page":1,"limit":1})
        else:logger.warning("CATALOG_READONLY provider=dreamship result=KEY_MISSING")
        key=os.getenv("PRINTWAY_ACCESS_TOKEN","").strip()
        if key:
            _get(client,"printway","https://apis.printway.io/v3/products/list",
                 {"pw-access-token":key,"Accept":"application/json"},{"page":1,"limit":1})
        else:logger.warning("CATALOG_READONLY provider=printway result=KEY_MISSING")
