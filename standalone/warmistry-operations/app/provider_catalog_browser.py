"""Staff-only, read-only supplier catalog browser.

Fetches public/merchant catalog metadata, never sends or edits orders.
Return small whitelisted fields only; never disclose credentials or raw HTTP data.
"""
from __future__ import annotations
import re
import httpx
from .config import settings

class CatalogError(Exception):
    pass

def _short(value, length=100):
    if isinstance(value,(str,int,float)) and not isinstance(value,bool):
        return str(value).strip()[:length]
    return ""

def _get(provider,url,headers,params=None,http=None):
    if not url.startswith("https://"):raise CatalogError("Invalid supplier HTTPS URL")
    own=http is None
    client=http or httpx.Client(timeout=12,follow_redirects=False)
    try:
        r=client.get(url,headers=headers,params=params or {})
        if r.status_code != 200:
            raise CatalogError(f"{provider} catalog GET HTTP {r.status_code}.")
        data=r.json()
        if not isinstance(data,(dict,list)):raise CatalogError("Catalog response schema unverified.")
        return data
    except (httpx.HTTPError,ValueError) as exc:
        raise CatalogError("Provider catalog could not be read; retry later.") from exc
    finally:
        if own:client.close()

def _variants(row, *, detail=False):
    arr=next((row.get(key) for key in ("variants","item_variants","product_variants","variant")
              if isinstance(row.get(key),list)),[])
    result=[]
    for v in (arr if detail else arr[:20]):
        if not isinstance(v,dict):continue
        result.append({
            "id":_short(v.get("id") or v.get("variant_id") or v.get("variantId"),55),
            "sku":_short(v.get("sku") or v.get("item_sku") or v.get("fulfilled_sku"),75),
            "name":_short(v.get("name") or v.get("title") or v.get("variant_title"),100),
            "size":_short(v.get("size") or v.get("size_name"),55),
            "color":_short(v.get("color") or v.get("color_name"),55),
        })
    return result

def _areas(row):
    arr=row.get("print_areas")
    if not isinstance(arr,list):arr=row.get("printareas")
    if not isinstance(arr,list):arr=[]
    result=[]
    for x in arr[:20]:
        if isinstance(x,dict):
            result.append({"key":_short(x.get("key") or x.get("id"),50),
                           "name":_short(x.get("name") or x.get("label"),85)})
    return result

def _normalize(row, *, detail=False):
    return {
        "id":_short(row.get("id") or row.get("product_id") or row.get("productId"),55),
        "code":_short(row.get("code") or row.get("product_code") or row.get("productCode") or row.get("sku"),100),
        "name":_short(row.get("name") or row.get("product_name") or row.get("productName") or row.get("title"),180),
        "variants":_variants(row,detail=detail),"print_areas":_areas(row),
        "schema_fields":sorted(str(k) for k in row.keys())[:40],
    }

def browse(provider:str,*,page:int=1,item_id:str="",http=None):
    if provider not in ("dreamship","printway"):raise CatalogError("Unsupported supplier.")
    if page<1 or page>100:raise CatalogError("Page must be 1..100.")
    if provider=="dreamship":
        if not settings.dreamship_token:raise CatalogError("Dreamship token not configured.")
        if item_id and not re.fullmatch(r"[1-9][0-9]{0,17}",item_id):
            raise CatalogError("Dreamship item ID must be numeric.")
        base="https://api.dreamship.com/v1/items/"
        url=base+(item_id+"/" if item_id else "")
        data=_get(provider,url,{"Authorization":"Bearer "+settings.dreamship_token,
                     "Accept":"application/json"},
                  {} if item_id else {"page":page,"limit":10},http)
        if item_id:
            row=data.get("data",data) if isinstance(data,dict) else {}
            records=[row] if isinstance(row,dict) else []
        else:
            records=data if isinstance(data,list) else data.get("data",[])
    else:
        if not settings.printway_token:raise CatalogError("Printway token not configured.")
        data=_get(provider,"https://apis.printway.io/v3/products/list",
                  {"pw-access-token":settings.printway_token,"Accept":"application/json"},
                  {"page":page,"limit":10},http)
        records=data.get("data",[]) if isinstance(data,dict) else data
    if not isinstance(records,list):raise CatalogError("Vendor catalog list schema needs vendor confirmation.")
    return {"provider":provider,"page":page,"items":[_normalize(v,detail=bool(item_id)) for v in records[:20] if isinstance(v,dict)],
            "total_page":int(data.get("totalPage") or 0) if isinstance(data,dict)
                           and str(data.get("totalPage") or "").isdigit() else None}
