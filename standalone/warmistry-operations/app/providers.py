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
from .fulfillment_times import acceptance, service_evidence
from .ingestion import obj, safe_http_url, shipping_phone
logger=logging.getLogger(__name__)
class ProviderError(Exception):pass
class AmbiguousSend(ProviderError):pass


class ProviderResponseError(ProviderError):
    def __init__(self, provider, response):
        super().__init__(f'{provider} returned an unsuccessful or invalid response')
        self.response = response

def artwork_area(raw):
    key = re.sub(r'^_?tib_design_link_?', '', str(raw or '').lower().strip())
    key = key.removeprefix('artwork_')
    if not key or key.isdigit():
        return ''
    return re.sub(r'[^a-z0-9_-]', '', key) or None


def artwork_manifest(item):
    """Resolve original named Teeinblue areas and explicit staff replacements.

    Multiple numeric _tib_design_link_N entries do NOT prove side order. With
    multiple numeric references, require explicit replacement files for each
    verified supplier area rather than risking front/back inversion.
    """
    values={}
    overrides={row.area:row.object_key for row in item.artwork_overrides}
    numeric=[]
    for row in obj(item.designs_json,[]):
        if not isinstance(row,dict):continue
        u=safe_http_url(row.get('url',''))
        if not u:continue
        k=artwork_area(row.get('key'))
        if k is None:raise ProviderError('Teiinblue print area cannot be resolved')
        if not k:
            numeric.append(u)
            continue
        if k in overrides:continue
        if k in values and values[k]!=('source',u):
            raise ProviderError(f'Conflicting Teeinblue URLs for print area {k}')
        values[k]=('source',u)
    if len(numeric)==1:
        default=re.sub(r'[^a-z0-9_\\-]','',(item.printarea_key or 'front').lower())
        if not default:raise ProviderError('Printarea key is missing')
        if default not in overrides and default in values and values[default]!=('source',numeric[0]):
            raise ProviderError('Conflicting original artwork on the same print area')
        values[default]=('source',numeric[0])
    for area,key in overrides.items():
        values[area]=('override',key)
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
        self.http=client
    def _request(self,method,url,**kwargs):
        try:
            if self.http is None:
                with httpx.Client(timeout=20,follow_redirects=False) as client:
                    r=client.request(method,url,**kwargs)
            else:
                r=self.http.request(method,url,**kwargs)
        except (httpx.TimeoutException,httpx.TransportError) as e:
            raise AmbiguousSend('No reliable response from provider; reconcile before resubmitting.') from e
        try:data=r.json()
        except ValueError:data={}
        if not r.is_success:
            raise ProviderError(f'{self.name} HTTP {r.status_code}: {str(data.get("message") or data.get("error") or "API error")[:150]}')
        if isinstance(data, dict) and data.get('success') is False:
            raise ProviderResponseError(self.name, data)
        if not isinstance(data,dict):
            raise ProviderError(f'{self.name} returned an unsuccessful or invalid response')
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
        return self.send_create(*self.prepare_create(external_ref, order, items))
    def prepare_create(self,external_ref,order,items):
        sh=obj(order.shipping_json)
        recipient = (sh.get('name') or order.customer_name or '').strip().split(maxsplit=1)
        lines=[]
        for i in items:
            if not i.blueprint_id.isdigit() or not i.print_provider_id.isdigit() or not i.variant_id.isdigit():
                raise ProviderError('Printify requires numeric blueprint_id, print_provider_id and variant_id per product base.')
            lines.append({'print_provider_id':int(i.print_provider_id),'blueprint_id':int(i.blueprint_id),
                         'variant_id':int(i.variant_id),'print_areas':validated_artworks(i),
                         'quantity':i.remaining,'external_id':i.shopify_id})
        body={'external_id':external_ref,'label':order.name,'line_items':lines,
              'shipping_method':1,'send_shipping_notification':False,
              'address_to':{'first_name':sh.get('firstName','') or sh.get('first_name','') or (recipient[0] if recipient else ''),
                            'last_name':sh.get('lastName','') or sh.get('last_name','') or (recipient[1] if len(recipient) > 1 else ''),
                            'email':order.customer_email,'phone':shipping_phone(sh) or '',
                            'country':sh.get('countryCodeV2') or sh.get('country_code') or sh.get('country',''),
                            'region':sh.get('provinceCode') or sh.get('province_code') or sh.get('province',''),
                            'address1':sh.get('address1',''),'address2':sh.get('address2',''),
                            'city':sh.get('city',''),'zip':sh.get('zip','')}}
        url=f'{self.base}/shops/{quote(settings.printify_shop_id,safe="")}/orders.json'
        return url, body
    def send_create(self,url,body):
        data=self._request('POST',url,headers=self.headers(),json=body)
        remote=data.get('id')
        if not isinstance(remote,str) or not remote.strip():raise AmbiguousSend('Printify did not return an order ID. Reconcile external_id before trying again.')
        return str(remote)
    def get(self,job):
        url=f'{self.base}/shops/{quote(settings.printify_shop_id,safe="")}/orders/{quote(job.remote_id,safe="")}.json'
        d=self._request('GET',url,headers=self.headers())
        shipments = provider_shipments(d)
        for shipment in shipments:
            if shipment.get('delivered_at'):
                shipment['status'] = 'delivered'
        return {'remote_id':str(d.get('id','')),'status':str(d.get('status','')),
                **acceptance(d), **service_evidence(d), 'shipments':shipments,'external_ref':d.get('external_id') or (d.get('metadata') or {}).get('shop_order_id') or ''}

class Dreamship(Provider):
    name='dreamship'
    base='https://api.dreamship.com/v1'
    def headers(self):
        if not settings.dreamship_token:raise ProviderError('Dreamship API key missing')
        return {'Authorization':f'Bearer {settings.dreamship_token}','Content-Type':'application/json'}
    def create(self,external_ref,order,items):
        return self.send_create(*self.prepare_create(external_ref,order,items))
    def prepare_create(self,external_ref,order,items, *, test_mode=None):
        sh=obj(order.shipping_json)
        lines=[]
        for i in items:
            if not i.variant_id.isdigit():raise ProviderError('Dreamship requires numeric item_variant id')
            arts=validated_artworks(i)
            lines.append({'item_variant':int(i.variant_id),'quantity':i.remaining,
                          'print_areas':[{'key':key,'url':url} for key,url in arts.items()]})
        body={'reference_id':external_ref,'test_order':settings.provider_test_mode if test_mode is None else test_mode,
              'shipping_method':'economy',
              'address':{'first_name':sh.get('firstName') or sh.get('first_name') or order.customer_name.split(' ')[0],
                         'last_name':sh.get('lastName') or sh.get('last_name') or ' '.join(order.customer_name.split(' ')[1:]),
                         'street1':sh.get('address1',''),'street2':sh.get('address2',''),
                         'city':sh.get('city',''),'state':sh.get('provinceCode') or sh.get('province',''),
                         'zip':sh.get('zip',''),'country':sh.get('countryCodeV2') or sh.get('country_code') or sh.get('country','')},
              'line_items':lines}
        if phone := shipping_phone(sh):
            body['address']['phone'] = phone
        return self.base+'/orders/',self.headers(),body
    def send_create(self,url,headers,body):
        data=self._request('POST',url,headers=headers,json=body)
        remote=data.get('id') or data.get('order_id')
        if not remote:raise AmbiguousSend('Dreamship did not return order ID. Use reference_id to reconcile.')
        return str(remote)
    def delivered_by_reference(self, reference):
        """Carrier delivery scans on a live order with the same merchant reference."""
        confirmed = set()
        for ref in dict.fromkeys((reference, reference.lstrip('#'))):
            result = self._request('GET', self.base+'/orders/', headers=self.headers(),
                                   params={'reference_id':ref, 'limit':2})
            rows = result.get('data') or []
            if len(rows) != 1 or rows[0].get('reference_id') != ref:
                continue
            oid = str(rows[0].get('id') or '')
            if not oid.isdigit():
                continue
            order = self._request('GET', self.base+'/orders/'+oid+'/', headers=self.headers())
            if str(order.get('id')) != oid or order.get('reference_id') != ref or order.get('test_order'):
                continue
            for parcel in normalize_shipments(dreamship_shipments(order)):
                if parcel.get('status', '').lower() == 'delivered':
                    confirmed.add(parcel['number'].upper())
        return confirmed

    def receipt_by_reference_and_parcel(self, reference, numbers):
        """Historical seller rows can omit the provider ID. Require a unique order and a parcel match."""
        ids = set()
        for ref in dict.fromkeys((reference, reference.lstrip('#'))):
            result = self._request('GET', self.base+'/orders/', headers=self.headers(),
                                   params={'reference_id':ref, 'limit':2})
            rows = result.get('data') or []
            if len(rows) > 1:
                return None
            for row in rows:
                if row.get('reference_id') == ref and str(row.get('id', '')).isdigit():
                    ids.add(str(row['id']))
        if len(ids) == 1:
            receipt = self.linked_receipt(ids.pop(), reference)
            if receipt and any(p['number'].upper() in numbers for p in receipt['parcels']):
                return receipt
        return None

    def linked_receipt(self, remote_id, reference):
        """Confirm a Teeinblue-linked live order before using its production or parcel status."""
        order = self._request('GET', self.base+'/orders/'+remote_id+'/', headers=self.headers())
        if (str(order.get('id')) != remote_id or order.get('test_order')
                or order.get('reference_id') not in (reference, reference.lstrip('#'))):
            return None
        status = normalize_status(order.get('status'))
        if status not in ('submitted', 'accepted', 'production', 'partial', 'shipped', 'delivered', 'cancelled'):
            return None
        return {'id': remote_id, 'status': status,
                **acceptance(order), 'parcels': normalize_shipments(dreamship_shipments(order))}

    def get(self,job):
        d=self._request('GET',self.base+'/orders/'+quote(job.remote_id,safe='')+'/',headers=self.headers())
        return {'remote_id':str(d.get('id','')),'status':str(d.get('status','')),
                **acceptance(d), **service_evidence(d), 'shipments':dreamship_shipments(d),'external_ref':d.get('reference_id') or ''}

class Printway(Provider):
    name='printway'
    base='https://apis.printway.io/v3'
    def headers(self):
        if not settings.printway_token:raise ProviderError('Printway access token missing')
        return {'pw-access-token':settings.printway_token,'Content-Type':'application/json'}
    @staticmethod
    def configured_path(envname):
        # Printway V3 endpoints vary between versions; verify with supplier before enabling.
        paths={'PRINTWAY_CREATE_PATH':'/order/create-new-order','PRINTWAY_DETAIL_PATH':'/order/detail'}
        path=os.getenv(envname,paths[envname])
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
                                           and mapping.maker_location))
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
                 'quantity':i.remaining}
            if product_location:
                row['product_location']=product_location
            for k,url in arts.items():row['artwork_'+k]=url
            rows.append(row)
        body={'order_id':external_ref,'firstName':sh.get('firstName') or order.customer_name.split(' ')[0],
              'lastName':sh.get('lastName') or ' '.join(order.customer_name.split(' ')[1:]),
              'shipping_email':order.customer_email,'shipping_phone':shipping_phone(sh),
              'shipping_address1':sh.get('address1',''),'shipping_address2':sh.get('address2',''),
              'shipping_city':sh.get('city',''),'shipping_zip':sh.get('zip',''),
              'shipping_province':sh.get('province',''),'shipping_province_code':sh.get('provinceCode',''),
              'shipping_country':sh.get('country',''),'shipping_country_code':sh.get('countryCodeV2',''),
              'shipping_service':os.getenv('PRINTWAY_SHIPPING_SERVICE','US'),'order_items':rows}
        path=self.configured_path('PRINTWAY_CREATE_PATH')
        return self.base+path,self.headers(),body
    def send_create(self,url,headers,body):
        d=self._request('POST',url,headers=headers,json=body)
        result=self.order_data(d)
        remote=result.get('pw_order_id') or result.get('order_id') or result.get('id')
        if remote and str(remote)!=body['order_id']:
            return str(remote)
        # A successful submission can return only the merchant reference.
        # Issue one lookup by that reference and require a distinct supplier ID.
        detail_path=self.configured_path('PRINTWAY_DETAIL_PATH')
        if '{id}' not in detail_path:
            try:
                response=self._request('GET',self.base+detail_path,headers=headers,
                                       json={'order_name':body['order_id']})
                detail=self.order_data(response)
                remote=detail.get('pw_order_id')
                if remote and str(remote)!=body['order_id'] and str(detail.get('order_name'))==body['order_id']:
                    return str(remote)
            except ProviderError:
                pass
        raise AmbiguousSend('Printway did not return a matching supplier order ID. Reconcile the existing submission.')
    def get(self,job):
        path=self.configured_path('PRINTWAY_DETAIL_PATH')
        if '{id}' in path:
            path=path.replace('{id}',quote(job.remote_id,safe=''))
            data=self._request('GET',self.base+path,headers=self.headers())
        else:
            # V3 /order/detail documents a JSON body for GET.
            data=self._request('GET',self.base+path,headers=self.headers(),json={'pw_order_id':job.remote_id})
        result=self.order_data(data)
        remote=result.get('pw_order_id') or result.get('id') or result.get('order_id')
        if not remote or str(remote)!=str(job.remote_id):
            raise ProviderError('Printway order detail did not identify the requested order')
        status=result.get('order_status') or result.get('status')
        if not status:
            lines=result.get('order_items') or []
            states=[str(line.get('order_status') or '') for line in lines if isinstance(line,dict)]
            if states and len(set(states))==1:
                status=states[0]
            elif any(normalize_status(state)=='shipped' for state in states):
                status='partially_fulfilled'
        return {'remote_id':str(remote),'status':str(status or ''),**acceptance(result), **service_evidence(result), 'shipments':provider_shipments(result),
                'external_ref':result.get('order_name') or result.get('order_id') or ''}

    @staticmethod
    def order_data(response):
        for key in ('data','result'):
            value = response.get(key)
            if isinstance(value, dict):
                return value
            if isinstance(value, list):
                return value[0] if len(value) == 1 and isinstance(value[0], dict) else {}
        return response

def provider_shipments(data):
    rows=[]
    for key in ('trackings','shipments','tracking'):
        value=data.get(key)
        if isinstance(value,list):
            rows.extend(value)
        elif isinstance(value,dict):
            rows.append(value)
    if data.get('tracking_number'):
        rows.append(data)
    return rows

def dreamship_shipments(order):
    """Dreamship can report parcels on the order and on each fulfillment."""
    rows = provider_shipments(order)
    for fulfillment in order.get('fulfillments') or []:
        if isinstance(fulfillment, dict):
            rows.extend(provider_shipments(fulfillment))
    return rows

PROVIDER_CLASSES={'printify':Printify,'printway':Printway,'dreamship':Dreamship}

def adapter(name,http=None):
    if name == 'merchize':
        from .merchize import Merchize
        return Merchize(http)
    if name not in PROVIDER_CLASSES:raise ProviderError('Unknown provider')
    return PROVIDER_CLASSES[name](http)

def normalize_status(raw:str):
    text=str(raw).strip().lower().replace('_','-').replace(' ','-')
    if text=='delivered':return 'delivered'
    if text in {'shipped','fulfilled','complete','completed'}:return 'shipped'
    if text in {'partial-fulfilled','partially-fulfilled','partially-shipped'}:return 'partial'
    if text in {'in-production','production','printing','inprocess','processing','on-production','ready-for-shipment'}:return 'production'
    if text=='accepted':return 'accepted'
    if text in {'cancelled','canceled'}:return 'cancelled'
    if text in {'failed','error','rejected','has-issues','payment-not-received'}:return 'attention'
    if text in {'submitted','pending','received','new','on-hold','sending-to-production'}:return 'submitted'
    return ''

def normalize_shipments(data):
    from .fulfillment_times import event_times
    result=[]
    for x in (data or []):
        if not isinstance(x,dict):continue
        number=str(x.get('number') or x.get('tracking_number') or x.get('tracking_code') or '').strip()
        if not number:continue
        carrier = str(x.get('carrier') or x.get('company') or x.get('tracking_company') or '')
        shipment={'number':number,'carrier':'UPS Mail Innovations' if carrier == 'ups_mail_innovations' else carrier,
                       'url':safe_http_url(x.get('url') or x.get('tracking_url') or x.get('carrier_url') or '')}
        if isinstance(x.get('status'),str) and x['status']:
            shipment['status']=x['status'][:80]
        for kind, at in event_times(x).items():
            if kind in ('handoff', 'delivered'):
                shipment[{'handoff': 'carrier_accepted_at', 'delivered': 'delivered_at'}[kind]] = at.isoformat()
        result.append(shipment)
    return result
