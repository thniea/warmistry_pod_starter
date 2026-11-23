"""Provider API adapters. No endpoint is invoked before human approval.

Provider requests are intentionally fail-closed if SKU variant/print area data is absent.
No retry after ambiguous creation failures. Resolve by provider reference first.
"""
from __future__ import annotations
import os, re, json, logging
from typing import Any
from urllib.parse import quote
import httpx
from .config import settings
from .ingestion import obj, safe_http_url
logger=logging.getLogger(__name__)
class ProviderError(Exception):pass
class AmbiguousSend(ProviderError):pass

def artwork_manifest(item):
    """Resolve original named Teeinblue areas and explicit staff replacements.

    Multiple numeric _tib_design_link_N entries do NOT prove side order. With
    multiple numeric references, require explicit replacement files for each
    verified supplier area rather than risking front/back inversion.
    """
    values={}
    numeric=[]
    for row in obj(item.designs_json,[]):
        if not isinstance(row,dict):continue
        u=safe_http_url(row.get('url',''))
        if not u:continue
        raw=str(row.get('key','')).lower().strip()
        k=re.sub(r'^_?tib_design_link_?','',raw)
        if k.startswith('artwork_'):k=k[len('artwork_'):]
        if not k or k.isdigit():
            numeric.append(u)
            continue
        k=re.sub(r'[^a-z0-9_\\-]','',k)
        if not k:raise ProviderError('Teiinblue print area cannot be resolved')
        if k in values and values[k]!=('source',u):
            raise ProviderError(f'Conflicting Teeinblue URLs for print area {k}')
        values[k]=('source',u)
    if len(numeric)==1:
        default=re.sub(r'[^a-z0-9_\\-]','',(item.printarea_key or 'front').lower())
        if not default:raise ProviderError('Printarea key is missing')
        if default in values and values[default]!=('source',numeric[0]):
            raise ProviderError('Conflicting original artwork on the same print area')
        values[default]=('source',numeric[0])
    for override in item.artwork_overrides:
        values[override.area]=('override',override.object_key)
    if len(numeric)>1 and not item.artwork_overrides:
        raise ProviderError('Multiple numbered Teeinblue design links are ambiguous: verify supplier print areas and upload front/back separately.')
    if not values:raise ProviderError('No original or replacement artwork available.')
    return values

def validated_artworks(item)->dict[str,str]:
    """Presign replacement artwork only when an authorized operation needs URLs."""
    from .artwork_storage import provider_artwork_url
    values=artwork_manifest(item)
    return {key:(provider_artwork_url(value) if kind=='override' else value)
            for key,(kind,value) in values.items()}

class Provider:
    name=''
    def __init__(self, client: httpx.Client|None=None):
        self.http=client or httpx.Client(timeout=20,follow_redirects=False)
    def _request(self,method,url,**kwargs):
        try:
            r=self.http.request(method,url,**kwargs)
        except (httpx.TimeoutException,httpx.TransportError) as e:
            raise AmbiguousSend('No reliable response from provider; reconcile before resubmitting.') from e
        try:data=r.json()
        except ValueError:data={}
        if not r.is_success:
            raise ProviderError(f'{self.name} HTTP {r.status_code}: {str(data.get("message") or data.get("error") or "API error")[:150]}')
        return data
    def create(self,external_ref:str,order,items)->str:
        raise NotImplementedError
    def get(self,job)->dict:
        raise NotImplementedError

class Printify(Provider):
    name='printify'
    base='https://api.printify.com/v1'
    def headers(self):
        if not settings.printify_token or not settings.printify_shop_id:raise ProviderError('Printify API token / Shop ID missing')
        return {'Authorization':f'Bearer {settings.printify_token}','User-Agent':'WarmistryOperations','Content-Type':'application/json'}
    def create(self,external_ref,order,items):
        sh=obj(order.shipping_json)
        lines=[]
        for i in items:
            if not i.blueprint_id.isdigit() or not i.print_provider_id.isdigit() or not i.variant_id.isdigit():
                raise ProviderError('Printify requires numeric blueprint_id, print_provider_id and variant_id per product base.')
            lines.append({'print_provider_id':int(i.print_provider_id),'blueprint_id':int(i.blueprint_id),
                         'variant_id':int(i.variant_id),'print_areas':validated_artworks(i),
                         'quantity':i.remaining,'external_id':i.shopify_id})
        body={'external_id':external_ref,'label':order.name,'line_items':lines,
              'shipping_method':1,'send_shipping_notification':False,
              'address_to':{'first_name':sh.get('firstName','') or sh.get('first_name','') or order.customer_name.split(' ')[0],
                            'last_name':sh.get('lastName','') or sh.get('last_name','') or ' '.join(order.customer_name.split(' ')[1:]),
                            'email':order.customer_email,'phone':sh.get('phone',''),
                            'country':sh.get('countryCodeV2') or sh.get('country_code') or sh.get('country',''),
                            'region':sh.get('provinceCode') or sh.get('province',''),
                            'address1':sh.get('address1',''),'address2':sh.get('address2',''),
                            'city':sh.get('city',''),'zip':sh.get('zip','')}}
        url=f'{self.base}/shops/{quote(settings.printify_shop_id,safe="")}/orders.json'
        data=self._request('POST',url,headers=self.headers(),json=body)
        remote=data.get('id')
        if not remote:raise AmbiguousSend('Printify did not return an order ID. Reconcile external_id before trying again.')
        return str(remote)
    def get(self,job):
        url=f'{self.base}/shops/{quote(settings.printify_shop_id,safe="")}/orders/{quote(job.remote_id,safe="")}.json'
        d=self._request('GET',url,headers=self.headers())
        return {'remote_id':str(d.get('id','')),'status':str(d.get('status','')),
                'shipments':d.get('shipments',[]) or []}

class Dreamship(Provider):
    name='dreamship'
    base='https://api.dreamship.com/v1'
    def headers(self):
        if not settings.dreamship_token:raise ProviderError('Dreamship API key missing')
        return {'Authorization':f'Bearer {settings.dreamship_token}','Content-Type':'application/json'}
    def create(self,external_ref,order,items):
        return self.send_create(*self.prepare_create(external_ref,order,items))
    def prepare_create(self,external_ref,order,items):
        sh=obj(order.shipping_json)
        lines=[]
        for i in items:
            if not i.variant_id.isdigit():raise ProviderError('Dreamship requires numeric item_variant id')
            arts=validated_artworks(i)
            lines.append({'item_variant':int(i.variant_id),'quantity':i.remaining,
                          'print_areas':[{'key':key,'url':url} for key,url in arts.items()]})
        body={'reference_id':external_ref,'test_order':settings.provider_test_mode,
              'shipping_method':'economy',
              'address':{'first_name':sh.get('firstName') or sh.get('first_name') or order.customer_name.split(' ')[0],
                         'last_name':sh.get('lastName') or sh.get('last_name') or ' '.join(order.customer_name.split(' ')[1:]),
                         'street1':sh.get('address1',''),'street2':sh.get('address2',''),
                         'city':sh.get('city',''),'state':sh.get('provinceCode') or sh.get('province',''),
                         'zip':sh.get('zip',''),'country':sh.get('countryCodeV2') or sh.get('country_code') or sh.get('country','')},
              'line_items':lines}
        return self.base+'/orders/',self.headers(),body
    def send_create(self,url,headers,body):
        data=self._request('POST',url,headers=headers,json=body)
        remote=data.get('id') or data.get('order_id')
        if not remote:raise AmbiguousSend('Dreamship did not return order ID. Use reference_id to reconcile.')
        return str(remote)
    def get(self,job):
        d=self._request('GET',self.base+'/orders/'+quote(job.remote_id,safe='')+'/',headers=self.headers())
        return {'remote_id':str(d.get('id','')),'status':str(d.get('status','')),
                'shipments':d.get('shipments',[]) or []}

class Printway(Provider):
    name='printway'
    base='https://apis.printway.io/v3'
    def headers(self):
        if not settings.printway_token:raise ProviderError('Printway access token missing')
        return {'pw-access-token':settings.printway_token,'Content-Type':'application/json'}
    @staticmethod
    def configured_path(envname):
        # Printway V3 endpoints vary between versions; verify with supplier before enabling.
        path=os.getenv(envname,'')
        if not path.startswith('/') or '..' in path or '//' in path:
            raise ProviderError(f'{envname} must be set to the exact verified Printway v3 path before production use.')
        return path
    def create(self,external_ref,order,items):
        return self.send_create(*self.prepare_create(external_ref,order,items))
    def prepare_create(self,external_ref,order,items):
        sh=obj(order.shipping_json)
        rows=[]
        for i in items:
            # The Shopify SKU (4nv_campaign_variant) is NOT Printway's Fulfilled SKU.
            from .models import DirectSku
            from .db import SessionLocal
            with SessionLocal() as db:
                mapping=db.get(DirectSku,i.sku)
                if mapping:
                    sku_approved=(mapping.confirmed and mapping.provider=='printway'
                                  and bool(mapping.fulfilled_sku and mapping.provider_variant_id
                                           and mapping.maker_location and mapping.product_location))
                    supplier_sku=mapping.fulfilled_sku
                    supplier_variant=mapping.provider_variant_id
                    maker=mapping.maker_location
                    product_location=mapping.product_location
                    expected=obj(mapping.printarea_keys_json,[])
                else:
                    sku_approved=False;supplier_sku='';supplier_variant=''
                    maker='';product_location='';expected=[]
            if not sku_approved or i.variant_id!=supplier_variant:
                raise ProviderError('Printway direct supplier SKU / variant requires verified mapping.')
            arts=validated_artworks(i)
            if not isinstance(expected,list) or not expected or set(arts)!=set(expected):
                raise ProviderError('Printway expected print areas do not match verified Product Base.')
            row={'product_name':i.title,'variant_title':i.variant,'item_sku':supplier_sku,
                 'variant_id':supplier_variant,'made_in_location':maker,
                 'product_location':product_location,'unfulfill_quantity':i.remaining}
            for k,url in arts.items():row['artwork_'+k]=url
            rows.append(row)
        body={'order_id':external_ref,'firstName':sh.get('firstName') or order.customer_name.split(' ')[0],
              'lastName':sh.get('lastName') or ' '.join(order.customer_name.split(' ')[1:]),
              'shipping_email':order.customer_email,'shipping_phone':sh.get('phone',''),
              'shipping_address1':sh.get('address1',''),'shipping_address2':sh.get('address2',''),
              'shipping_city':sh.get('city',''),'shipping_zip':sh.get('zip',''),
              'shipping_province':sh.get('province',''),'shipping_province_code':sh.get('provinceCode',''),
              'shipping_country':sh.get('country',''),'shipping_country_code':sh.get('countryCodeV2',''),
              'shipping_service':os.getenv('PRINTWAY_SHIPPING_SERVICE','US'),'order_items':rows}
        path=self.configured_path('PRINTWAY_CREATE_PATH')
        return self.base+path,self.headers(),body
    def send_create(self,url,headers,body):
        d=self._request('POST',url,headers=headers,json=body)
        result=d.get('result') if isinstance(d.get('result'),dict) else d
        remote=result.get('pw_order_id') or result.get('order_id') or result.get('id')
        if not remote or str(remote)==body['order_id']:
            raise AmbiguousSend('Printway did not return a distinct supplier order ID. Use order_id to reconcile.')
        return str(remote)
    def get(self,job):
        path=self.configured_path('PRINTWAY_DETAIL_PATH')
        # Format supported path with escaped remote id, if the account's V3 endpoint uses a path parameter.
        if '{id}' in path:path=path.replace('{id}',quote(job.remote_id,safe=''))
        data=self._request('GET',self.base+path,headers=self.headers(),params={'pw_order_id':job.remote_id} if '{id}' not in self.configured_path('PRINTWAY_DETAIL_PATH') else None)
        result=data.get('result') if isinstance(data.get('result'),dict) else data
        tracking=result.get('tracking') or result.get('shipments') or []
        if isinstance(tracking,dict):tracking=[tracking]
        if result.get('tracking_number'):
            tracking.append({'number':result.get('tracking_number'),'carrier':result.get('tracking_company',''),'url':result.get('tracking_url','')})
        return {'remote_id':str(result.get('pw_order_id') or result.get('id') or result.get('order_id') or job.remote_id),
                'status':str(result.get('status') or ''),'shipments':tracking}

PROVIDER_CLASSES={'printify':Printify,'printway':Printway,'dreamship':Dreamship}

def adapter(name,http=None):
    if name not in PROVIDER_CLASSES:raise ProviderError('Unknown provider')
    return PROVIDER_CLASSES[name](http)

def normalize_status(raw:str):
    text=str(raw).strip().lower().replace('_','-')
    if text in {'shipped','fulfilled','delivered','complete','completed','partial-fulfilled','partial-fulfilled'}:return 'shipped'
    if text in {'in-production','production','printing','inprocess','processing','on-production','ready-for-shipment'}:return 'production'
    if text in {'cancelled','canceled','failed','error'}:return 'attention'
    return 'submitted'

def normalize_shipments(data):
    result=[]
    for x in (data or []):
        if not isinstance(x,dict):continue
        number=str(x.get('number') or x.get('tracking_number') or x.get('tracking_code') or '').strip()
        if not number:continue
        result.append({'number':number,'carrier':str(x.get('carrier') or x.get('company') or x.get('tracking_company') or ''),
                       'url':safe_http_url(x.get('url') or x.get('tracking_url') or '')})
    return result
