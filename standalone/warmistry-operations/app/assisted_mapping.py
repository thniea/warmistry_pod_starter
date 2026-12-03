"""Assisted Product Base -> provider catalog matching. Read-only discovery, no auto approval.

All candidates are proposals. No IDs are inferred from similarly named products.
Printway Product Detail is a read-only POST on the catalog endpoint, never an order POST.
"""
from __future__ import annotations
import re
import json
from datetime import datetime,timedelta,timezone
from sqlalchemy import select
from .models import DirectSku,State
from .db import SessionLocal
import httpx
from .config import settings
from .provider_catalog_browser import browse, CatalogError, _normalize
from .teeinblue_mcp import TeeinblueMCP, TeeinblueMCPError, _single_product, _list_data

class MatchingError(Exception):pass

def source_product(base_id:str, client=None):
    if not re.fullmatch(r'[1-9][0-9]{0,10}',str(base_id)):
        raise MatchingError("The Product Base ID must be a positive number.")
    result={'id':str(base_id),'name':'','catalog_code':'','variants':[],'areas':[],'status':'manual'}
    if not (settings.teeinblue_mcp_token and settings.teeinblue_mcp_url):
        with SessionLocal() as db:
            entry=db.get(State,'tib_base:'+str(base_id))
            if entry:
                cached=json.loads(entry.value)
                if cached['status']=='verified' and datetime.fromisoformat(cached['checked_at'])>datetime.now(timezone.utc)-timedelta(hours=2):
                    return cached
        result['message']="Teeinblue MCP is not configured on the web service. Enter the Shopify SKU and Teeinblue variant from the Product Base for manual verification."
        return result
    api=None
    try:
        api=TeeinblueMCP(client)
        api.initialize()
        available=api.discovery()
        if not all(t in available for t in ('get-product-tool','list-product-variants-tool','list-printareas-tool')):
            raise MatchingError("Teeinblue MCP is missing the tools needed to read the Product Base, variants or print areas.")
        product=_single_product(api.call('get-product-tool',{'product_id':int(base_id)}))
        if str(product.get('id',''))!=str(base_id):
            raise MatchingError("Teeinblue returned a different Product Base ID. Automatic mapping has stopped.")
        variants=_list_data(api.call('list-product-variants-tool',{'product_id':int(base_id)}),'variants')
        areas=_list_data(api.call('list-printareas-tool',{'product_id':int(base_id)}),'printareas')
        result['name']=str(product.get('title') or product.get('name') or '')[:160]
        result['catalog_code']=str(product.get('fulfillment_catalog_id') or product.get('catalog_id') or product.get('catalogId') or '')[:80]
        result['variants']=[{
            'id':str(v.get('id') or '')[:80],
            'sku':str(v.get('sku') or '')[:100],
            'title':str(v.get('title') or v.get('name') or '')[:160]
        } for v in variants[:80] if isinstance(v,dict)]
        result['areas']=[{
            'id':str(a.get('id') or '')[:80],
            'name':str(a.get('name') or a.get('position') or '')[:80]
        } for a in areas[:30] if isinstance(a,dict)]
        result['status']='verified'
        result['message']='The Product Base was verified through Teeinblue MCP. Confirm the corresponding provider and variant.'
        return result
    except (TeeinblueMCPError,httpx.HTTPError) as exc:
        result['status']='unavailable'
        result['message']='Could not verify the Product Base through Teeinblue MCP. Check the token and endpoint on the web service.'
        return result
    finally:
        if api is not None:api.close()

def refresh_draft_bases(limit=4):
    """Share read-only MCP evidence with the web service through the existing database."""
    if not (settings.teeinblue_mcp_token and settings.teeinblue_mcp_url):
        return {'checked':0,'verified':0}
    now=datetime.now(timezone.utc)
    with SessionLocal() as db:
        bases=db.scalars(select(DirectSku.teeinblue_product_base_id).where(
            DirectSku.confirmed.is_(False)).distinct()).all()
        checked={row.key:json.loads(row.value)['checked_at'] for row in
                 db.scalars(select(State).where(State.key.like('tib_base:%')))}
    pending=sorted((base for base in bases if re.fullmatch(r'[1-9][0-9]{0,10}',base or '')),
                   key=lambda base:checked.get('tib_base:'+base,''))
    count=verified=0
    for base in pending[:limit]:
        key='tib_base:'+base
        if key in checked and datetime.fromisoformat(checked[key])>now-timedelta(hours=1):
            break
        try:
            evidence=source_product(base)
        except MatchingError:
            evidence={'id':base,'status':'unavailable'}
        evidence['checked_at']=now.isoformat()
        if evidence['status']=='verified':
            evidence['message']='The sync retrieved this Product Base from Teeinblue at '+evidence['checked_at']
            verified+=1
        with SessionLocal.begin() as db:
            db.merge(State(key=key,value=json.dumps(evidence,ensure_ascii=False)))
        count+=1
    return {'checked':count,'verified':verified}

def candidate_products(provider:str,search:str='',code:str='',pages:int=3):
    """Discover candidates, not equivalence claims. Bounded catalog reads."""
    if provider not in ('printway','dreamship'):
        raise MatchingError('Only Printway and Dreamship are supported.')
    if code:
        if provider=='printway':
            # Exact Product Code uses supplier's read-only detail POST, NOT order-create.
            return [printway_detail(code)]
        detail=browse('dreamship',item_id=code)
        return detail['items']
    out=[]
    term=search.lower().strip()
    for p in range(1,pages+1):
        result=browse(provider,page=p)
        rows=result['items']
        if not rows:break
        for row in rows:
            haystack=' '.join(str(row.get(k) or '') for k in ('name','code','id')).lower()
            if not term or term in haystack or all(w in haystack for w in term.split()[:4]):
                out.append(row)
        if len(rows)<10:break
    return out[:40]

def printway_detail(code:str,http=None):
    """Read-only Printway POST /products/detail, NOT /order/create-new-order."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',code or ''):
        raise MatchingError('Invalid Printway product code.')
    if not settings.printway_token:raise MatchingError('The Printway API token has not been configured.')
    owned=http is None
    client=http or httpx.Client(timeout=18,follow_redirects=False)
    try:
        response=client.post(
            'https://apis.printway.io/v3/products/detail',
            headers={'pw-access-token':settings.printway_token,'Accept':'application/json',
                     'Content-Type':'application/json'},
            json={'code':code})
        if response.status_code!=200:
            raise MatchingError('Printway Product Detail API HTTP '+str(response.status_code))
        raw=response.json()
        if not isinstance(raw,dict):raise MatchingError('Printway Product Detail returned invalid JSON.')
        detail=raw.get('data') or raw.get('result')
        if isinstance(detail,list):
            detail=detail[0] if detail and isinstance(detail[0],dict) else {}
        if not isinstance(detail,dict):raise MatchingError('The Printway Product Detail response is missing its data object.')
        row=_normalize(detail,detail=True)
        if not row['code']:row['code']=code
        # Locations may be on product or variant; surface both without inventing defaults.
        row['made_in_location']=str(detail.get('made_in_location') or '')[:80]
        row['product_location']=str(detail.get('product_location') or '')[:80]
        row['location_fields']=[k for k in detail if 'location' in k.lower()][:20]
        row['source']='printway_product_detail'
        return row
    except (httpx.HTTPError,ValueError,TypeError) as exc:
        raise MatchingError('Could not retrieve product details from Printway.') from exc
    finally:
        if owned:client.close()
