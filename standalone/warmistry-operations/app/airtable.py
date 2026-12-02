"""Read-only Airtable importer. NEVER creates supplier orders.

Airtable is the upstream source. The existing PostgreSQL schema stores
orders, customer records, artwork links, staff QA and fulfillment state.
A schema preflight fails closed when order and line-item relations are unclear.
"""
from __future__ import annotations
import json, logging, re, time
from datetime import datetime, timezone
from urllib.parse import quote
import httpx
from sqlalchemy import select
from .config import settings
from .db import SessionLocal
from .ingestion import record_order, safe_http_url, j, customization_uuid
from .models import State, Activity
from .shipment_evidence import tracking_ids

log = logging.getLogger(__name__)
TABLES = {
    'orders':'[Sync] Orders',
    'items':'[Sync] Order items',
    'products':'[Sync] Product Management',
    'customers':'[Sync] Customer'
}
ALIASES = {
 'orders':{
   'id':['Order ID','Shopify Order ID','Order Id'],
   'number':['Order Number','Order #','Order Name','Order No'],
   'delivery_due':['Original promised delivery date','Promised delivery date'],
   'delivery_zone':['Delivery promise timezone','Delivery timezone'],
   'date':['Order Date','Created At','Created Time'],
   'created':['Created At'],
   'updated':['Last Modified','Last Modified Time','Updated At','Updated Time'],
   'name':['Customer Name','Shipping Name','Customer Full Name'],
   'email':['Customer Email','Email'], 'phone':['Customer Phone','Phone'],
   'recipient_name':['Shipping Name','Recipient Name'],
   'shipping_phone':['Shipping Phone','Shipping Address Phone','Recipient Phone','Shipping Phone Number'],
   'address':['Shipping Address','Shipping Address Full','Customer Address'],
   'address1':['Shipping Address 1','Shipping Address1','Shipping Street','Address 1','Address1'],
   'address2':['Shipping Address 2','Shipping Address2','Address 2','Address2'],
   'city':['Shipping City','City'], 'province':['Shipping State','Shipping Province','State','Province'],
   'zip':['Shipping Zip','Shipping Zip Code','Shipping Postal Code','Postal Code','Zip','Zip Code'],
   'country':['Shipping Country Code','Country Code','Country','Shipping Country'],
   'amount':['Total Price','Order Total','Total','Amount'],
   'currency':['Currency','Currency Code'],
   'payment':['Financial Status','Payment Status','Payment'],
   'fulfillment':['Fulfillment Status','Fulfillment'],
   'shipment':['Shipment Status','Shipping Status'],
   'tracking':['Tracking Number','Tracking Numbers'], 'tracking_url':['Tracking URL','Tracking Link'],
   'shipped_at':['Shipped At','Shipped Date'], 'refunded':['Total Refunded','Refunded Amount'],
   'cancelled':['Cancelled','Canceled','Cancel Status'],
   'customer_link':['Customer','Customer Link','Customer Record'],
   'notes':['Notes','Order Note','Customer Note']},
 'items':{
   'id':['Order Item ID','Line Item ID','Shopify Line Item ID'],
   'order_link':['Order','Orders','Order Link','Order Record','[Sync] Orders'],
   'order_id':['Order ID','Shopify Order ID','Order Number'],
   'title':['Product Name','Product Title','Item Name','Line Item Name','Title'],
   'sku':['SKU','Product SKU','Variant SKU','Item SKU'],
   'variant':['Variant','Variant Title','Variant Name','Product Variant'],
   'quantity':['Quantity','Qty','Ordered Quantity'],
   'line_total':['Line Total','Total','Item Total'],
   'unit_price':['Unit Price','Price'],
   'remaining':['Unfulfilled Quantity','Remaining Quantity','Fulfillable Quantity'],
   'design':['Design URL','Design URLs','Design Link','Design Files','Print File','Print Files',
             'Print URL','Print Ready File','Artwork','Artwork URL','Artwork Link',
             'Teeinblue Design URL','Teeinblue Design Link','_tib_design_link_1','_tib_design_link_2'],
   'preview':['Image Preview','Preview URL','Preview Image','Preview','Mockup URL'],
   'personalization':['Personalization','Customization','Custom Attributes','Properties','Options'],
   'provider':['Supplier','Fulfillment Provider','Provider','Print Provider','Factory','Print Factory','Xưởng'],
   'shopify_product':['Product ID','Shopify Product ID'],
   'product_link':['Product','Product Link','Product Base','Product Management','[Sync] Product Management']},
 'products':{
   'sku':['SKU','Product SKU','Variant SKU'],
   'provider':['Supplier','Fulfillment Provider','Provider','Print Provider','Factory','Xưởng']},
 'customers':{
   'id':['Customer ID','Shopify Customer ID'],
   'name':['Display Name','Customer Name','Full Name','Name'],
   'email':['Customer Email','Email'], 'phone':['Customer Phone','Phone'],
   'address':['Default Address','Shipping Address','Address'],
   'address1':['Shipping Address1','Address 1','Address1'],
   'city':['Shipping City','City'], 'province':['Shipping State','Province','State'],
   'zip':['Shipping Zip','Zip Code','Zip'],
   'country':['Country','Country Code','Shipping Country Code']}
}

class AirtableError(Exception): pass

def _norm(s): return re.sub(r'[^a-z0-9]', '', str(s).lower())
def _val(v):
    if v is None:return ''
    if isinstance(v,(list,tuple)):
        if len(v)==1:return _val(v[0])
        return ', '.join(str(_val(x)) for x in v if _val(x))
    if isinstance(v,dict):return v.get('name') or v.get('text') or v.get('value') or ''
    return str(v).strip()
def _str(fields,mapping,key):return _val(fields.get(mapping.get(key,'')))
def _get(fields,mapping,key):return fields.get(mapping.get(key,''))
def _list(v):return v if isinstance(v,list) else [v] if v else []
def _integer(v,default=1):
    try:return max(0,int(float(_val(v))))
    except (ValueError,TypeError):return default
def _config():
    try:
        data=json.loads(settings.airtable_fields_json or '{}')
        if isinstance(data,dict):return data
    except (TypeError,ValueError):pass
    raise AirtableError('AIRTABLE_FIELDS_JSON must be a JSON object')

class Airtable:
    def __init__(self,client=None,*,retry_rate_limit=True):
        self.retry_rate_limit=retry_rate_limit
        self.client=client or httpx.Client(timeout=25,follow_redirects=False)
        self.owned=client is None
    def close(self):
        if self.owned:self.client.close()
    def _get(self,path,params=None):
        if not settings.airtable_token:raise AirtableError('Airtable personal access token not configured')
        headers={'Authorization':'Bearer '+settings.airtable_token,'Accept':'application/json'}
        for attempt in range(3):
            try:
                response=self.client.get('https://api.airtable.com/v0/'+path,params=params,headers=headers)
            except httpx.HTTPError as exc:raise AirtableError('Airtable network error') from exc
            if response.status_code==429 and self.retry_rate_limit and attempt<2:
                time.sleep(30);continue
            if response.status_code!=200:
                code='unknown'
                try:
                    error=response.json().get('error') or {}
                    code=str(error.get('type') if isinstance(error,dict) else error)[:70]
                except (TypeError,ValueError):pass
                raise AirtableError(f'Airtable HTTP {response.status_code}: {code}')
            try:return response.json()
            except ValueError as exc:raise AirtableError('Airtable response is not JSON') from exc
        raise AirtableError('Airtable rate limit exceeded')
    def schema(self):
        return self._get('meta/bases/'+quote(settings.airtable_base_id,safe='')+'/tables')['tables']
    def records(self,table_id,max_pages=100):
        rows=[];offset=None
        for _ in range(max_pages):
            params={'pageSize':100}
            if offset:params['offset']=offset
            response=self._get(quote(settings.airtable_base_id,safe='')+'/'+quote(table_id,safe=''),params)
            rows.extend(response.get('records') or [])
            offset=response.get('offset')
            if not offset:return rows
            time.sleep(.23)
        raise AirtableError('Table exceeds safe page limit; no partial sync performed')

    def dispatch_record(self, platform_id, reference):
        """Read only identity and dispatch fields. Multiple matches require reconciliation."""
        table = _tables(self.schema()).get('orders')
        columns = _columns('orders', table) if table else {}
        required = {'id', 'number', 'payment', 'fulfillment'}
        if not required <= columns.keys():
            raise AirtableError('Orders table is missing identity, payment or fulfillment fields.')
        keys = required | {'cancelled', 'shipment', 'tracking', 'tracking_url', 'shipped_at', 'refunded'}
        fields = {key: name for key, name in columns.items() if key in keys}
        terms = []
        for key, values in [('id', (platform_id, 'gid://shopify/Order/' + platform_id)),
                            ('number', (reference, '#' + reference))]:
            name = fields[key]
            if any(char in name for char in '{}\\'):
                raise AirtableError('Unsupported Airtable identity field name.')
            terms.extend('({' + name + '}&"")=' + json.dumps(value) for value in values)
        response = self._get(quote(settings.airtable_base_id, safe='') + '/' + quote(table['id'], safe=''),
                             {'filterByFormula': 'OR(' + ','.join(terms) + ')', 'maxRecords': 2,
                              'fields[]': list(fields.values())})
        records = response.get('records')
        if not isinstance(records, list) or len(records) != 1 or response.get('offset'):
            raise AirtableError('A single matching Airtable order is required.')
        values = records[0]['fields']
        return {key: _val(values.get(name)) for key, name in fields.items()}

def _tables(schema):
    config={'orders':settings.airtable_orders_table or TABLES['orders'],
            'items':settings.airtable_items_table or TABLES['items'],
            'products':settings.airtable_products_table or TABLES['products'],
            'customers':settings.airtable_customers_table or TABLES['customers']}
    result={}
    for kind,name in config.items():
        matches=[t for t in schema if t.get('id')==name or t.get('name','').lower()==name.lower()]
        if len(matches)==1:result[kind]=matches[0]
    return result

def _columns(kind,table):
    fields=table.get('fields') or []
    names={_norm(f.get('name')):f['name'] for f in fields}
    names.update({_norm(f.get('id')):f['name'] for f in fields})
    overrides=_config().get(kind) or {}
    if not isinstance(overrides,dict):raise AirtableError('Field map must be a JSON object for '+kind)
    mapping={}
    for field,aliases in ALIASES[kind].items():
        options=([overrides[field]] if overrides.get(field) else [])+aliases
        for name in options:
            candidate=names.get(_norm(name))
            if candidate:
                mapping[field]=candidate
                break
    return mapping

def describe(client=None):
    if not settings.airtable_token or not settings.airtable_base_id:
        return {'configured':False,'tables':{},'issues':['Missing AIRTABLE_TOKEN or AIRTABLE_BASE_ID']}
    api=client or Airtable()
    try:
        schema=api.schema()
        tables=_tables(schema)
        result={'configured':True,'tables':{},'issues':[],
                'available_tables':[{'name':str(t.get('name',''))[:120],
                                     'id':str(t.get('id',''))[:80]}
                                    for t in schema[:80]]}
        for kind in TABLES:
            table=tables.get(kind)
            if not table:
                result['tables'][kind]={'found':False,'fields':[],'mapped':{}}
                if kind in ('orders','items'):result['issues'].append('Required table missing: '+kind)
                continue
            mapping=_columns(kind,table)
            result['tables'][kind]={'found':True,'name':table['name'],
                'fields':[f['name'] for f in table['fields']],'mapped':mapping}
        for kind,keys in [('orders',['id','number']),('items',['sku','title']),
                          ('items',['order_link','order_id'])]:
            mapping=result['tables'].get(kind,{}).get('mapped',{})
            if not any(x in mapping for x in keys):
                result['issues'].append('Missing '+kind+': '+' or '.join(keys))
        return result
    finally:
        if client is None:api.close()

def _designs(fields,mapping):
    candidates=[(name,value) for name,value in fields.items()
                if re.search(r'(?i)(design|artwork|print.?file|tib_design|print.?ready)',name)]
    if mapping.get('design') and mapping['design'] in fields:
        candidates.insert(0,(mapping['design'],fields[mapping['design']]))
    result=[];seen=set()
    for name,value in candidates:
        for v in _list(value):
            url=(v.get('url') if isinstance(v,dict) else _val(v))
            if not isinstance(url,str):continue
            urls=re.split(r'[\s,]+',url) if isinstance(v,str) else [url]
            for entry in urls:
                safe=safe_http_url(entry)
                if safe and safe not in seen:
                    result.append({'key':name,'url':safe});seen.add(safe)
    return result[:20]

def _preview_link(value):
    """Best-effort Airtable attachment preview. NEVER use as a print-ready asset."""
    for entry in _list(value):
        if isinstance(entry,str):
            url=safe_http_url(entry)
            if url:return url
        if isinstance(entry,dict):
            candidates=[entry.get('url')]
            thumbs=entry.get('thumbnails') or {}
            if isinstance(thumbs,dict):
                for size in ('large','full','small'):
                    candidate=thumbs.get(size) or {}
                    if isinstance(candidate,dict):candidates.append(candidate.get('url'))
            for candidate in candidates:
                url=safe_http_url(candidate)
                if url:return url
    return ''

def _preview_customization(value):
    """Keep the original customization UUID when Airtable rehosts the checkout preview."""
    keys = set()
    for entry in _list(value):
        filename = entry.get('filename', '') if isinstance(entry, dict) else ''
        url = entry.get('url', '') if isinstance(entry, dict) else entry
        names = [filename]
        if isinstance(url, str) and url.startswith('https://cdn.teeinblue.com/customizations/'):
            names.append(url.split('?', 1)[0].removeprefix('https://cdn.teeinblue.com/customizations/'))
        for name in names:
            if isinstance(name, str) and name.lower().endswith(('.jpg','.jpeg','.png')):
                uid = customization_uuid(name.rsplit('.', 1)[0])
                if uid:
                    keys.add(uid)
    return next(iter(keys)) if len(keys) == 1 else ''


def _properties(fields):
    result=[]
    for key,val in fields.items():
        if re.search(r'(?i)(personaliz|customiz|custom.?field|^options?$|engraving|upload.?photo|pet.?name)',key):
            value=val if isinstance(val,(str,int,float,bool)) else j(val)
            result.append({'key':key,'value':str(value)[:3000]})
    return result[:50]

def _address(fields,mapping):
    raw=_get(fields,mapping,'address')
    address=dict(raw) if isinstance(raw,dict) else {}
    for target,source in [('address1','address1'),('address2','address2'),('city','city'),
                          ('provinceCode','province'),('zip','zip'),('countryCodeV2','country')]:
        val=_str(fields,mapping,source)
        if val:address[target]=val
    if isinstance(raw,str) and raw.strip() and not address.get('address1'):
        address['address1']=raw.strip()
    return address

def _paid(s):
    v=_norm(s)
    if v in ('paid','fullypaid','paymentreceived','success','completed'):return 'PAID'
    if v=='partiallyrefunded':return 'PARTIALLY_REFUNDED'
    if v in ('partiallypaid','partial'):return 'PARTIALLY_PAID'
    if v in ('refunded','voided','cancelled'):return 'VOIDED'
    return 'PENDING'

def _tokens(value):
    if isinstance(value,list):return [_val(x) for x in value if _val(x)]
    if isinstance(value,str) and value.strip():return [value.strip()]
    return []

def build_orders(orders,items,products=None,customers=None,maps=None):
    """Join linked record IDs or unique exact order identifiers. Never guess relations."""
    maps=maps or {};om=maps['orders'];im=maps['items']
    pm=maps.get('products',{});cm=maps.get('customers',{})
    products=products or [];customers=customers or []
    product_by_id={row['id']:row['fields'] for row in products}
    product_by_sku={_str(row['fields'],pm,'sku'):row['fields']
                    for row in products if _str(row['fields'],pm,'sku')}
    customer_by_id={row['id']:row['fields'] for row in customers}
    customer_by_email={_str(row['fields'],cm,'email').lower():row['fields']
                       for row in customers if _str(row['fields'],cm,'email')}
    keys={};ambiguous=set()
    for row in orders:
        fields=row.get('fields') or {}
        for key in (row['id'],_str(fields,om,'id'),_str(fields,om,'number')):
            if not key:continue
            if key in keys and keys[key]!=row['id']:ambiguous.add(key)
            else:keys[key]=row['id']
    grouped={row['id']:[] for row in orders};orphan=0
    for row in items:
        f=row.get('fields') or {}
        tokens=_tokens(_get(f,im,'order_link')) or _tokens(_get(f,im,'order_id'))
        matches={keys[x] for x in tokens if x in keys and x not in ambiguous}
        if len(matches)!=1:orphan+=1;continue
        oid=next(iter(matches))
        linked=_tokens(_get(f,im,'product_link'))
        product=product_by_id.get(linked[0],{}) if len(linked)==1 else {}
        if not product:product=product_by_sku.get(_str(f,im,'sku'),{})
        provider=_str(f,im,'provider') or _str(product,pm,'provider')
        quantity=_integer(_get(f,im,'quantity'),1)
        remaining=_integer(_get(f,im,'remaining'),quantity)
        source_id=_str(f,im,'id')
        line_id='gid://shopify/LineItem/'+source_id if source_id.isdigit() else 'airtable:line:'+row['id']
        properties=_properties(f)
        if provider:properties.append({'key':'_tib_provider','value':provider})
        for index,art in enumerate(_designs(f,im),1):
            properties.append({'key':'_tib_design_link_'+str(index),'value':art['url']})
        attachment = _get(f, im, 'preview')
        preview = _preview_link(attachment)
        if preview:
            prop = {'key':'Airtable Image Preview','value':preview}
            uid = _preview_customization(attachment)
            if uid:
                prop['customization_uuid'] = uid
            properties.append(prop)
        grouped[oid].append({'id':line_id,'title':_str(f,im,'title') or _str(f,im,'sku') or 'Unknown item',
            'product_id':_str(f,im,'shopify_product'),
            'sku':_str(f,im,'sku'),'variantTitle':_str(f,im,'variant'),
            'line_total':_str(f,im,'line_total'), 'unit_price':_str(f,im,'unit_price'),
            'currentQuantity':quantity,'unfulfilledQuantity':remaining,'customAttributes':properties})
    if items and not any(grouped.values()):
        raise AirtableError('No order items matched to orders; check Airtable linked fields')
    normalized=[];skipped=0
    for row in orders:
        lines=grouped[row['id']]
        if not lines:skipped+=1;continue
        f=row.get('fields') or {}
        email=_str(f,om,'email');name=_str(f,om,'name');phone=_str(f,om,'phone')
        linked=_tokens(_get(f,om,'customer_link'))
        cf=customer_by_id.get(linked[0],{}) if len(linked)==1 else customer_by_email.get(email.lower(),{})
        email=email or _str(cf,cm,'email')
        name=name or _str(cf,cm,'name')
        phone=phone or _str(cf,cm,'phone')
        address=_address(f,om) or _address(cf,cm)
        if ship_name := _str(f,om,'recipient_name'):
            address['name'] = ship_name
        elif name:
            address.setdefault('name',name)
        if recipient_phone := _str(f,om,'shipping_phone'):
            address['phone'] = recipient_phone
        cid=_str(cf,cm,'id') or email or (_str(f,om,'id') if name else '')
        if cid and not cid.startswith('gid://'):cid='airtable:customer:'+cid
        source_id=_str(f,om,'id')
        oid=source_id if source_id.startswith('gid://shopify/Order/') else (
            'gid://shopify/Order/'+source_id if source_id.isdigit() else 'airtable:order:'+row['id'])
        date=_str(f,om,'updated') or _str(f,om,'date') or row.get('createdTime')
        try:date=datetime.fromisoformat(str(date).replace('Z','+00:00')).isoformat()
        except (TypeError,ValueError):date=datetime.now(timezone.utc).isoformat()
        normalized.append({'id':oid,'name':_str(f,om,'number') or source_id or row['id'],
            'promised_delivery_date':_str(f,om,'delivery_due'), 'delivery_timezone':_str(f,om,'delivery_zone'),
            'createdAt':_str(f,om,'date'), 'source_created_at':_str(f,om,'created'), 'updatedAt':date,
            'airtable_shipment':({'status':_str(f,om,'shipment'), 'numbers':tracking_ids(_str(f,om,'tracking'))}
                                if 'shipment' in om else None),
            'phone':_str(f,om,'phone'), 'sales_amount':_str(f,om,'amount'), 'sales_refunded':_str(f,om,'refunded'), 'source_financial_status':_str(f,om,'payment'),
            'customer':{'id':cid,'displayName':name or 'Customer',
              'defaultEmailAddress':{'emailAddress':email},'defaultPhoneNumber':{'phoneNumber':phone}},
            'shippingAddress':address,'displayFinancialStatus':_paid(_str(f,om,'payment')),
            'displayFulfillmentStatus':_str(f,om,'fulfillment') or 'UNFULFILLED',
            'currentTotalPriceSet':{'shopMoney':{'amount':_str(f,om,'amount') or '0',
                                                 'currencyCode':_str(f,om,'currency') or 'USD'}},
            'note':_str(f,om,'notes'),
            'cancelledAt':date if _norm(_str(f,om,'cancelled')) in ('1','true','yes','cancelled','canceled') else None,
            'lineItems':{'nodes':lines},'customAttributes':[]})
    return normalized,{'orphan_items':orphan,'orders_without_items':skipped}

def sync_airtable(max_pages=100,client=None,force=False):
    """Use upserts from existing ingestion; never call supplier creation APIs."""
    if not settings.airtable_token or not settings.airtable_base_id:
        return {'status':'not_configured','orders':0,'skipped':0}
    seconds=max(5,settings.airtable_sync_interval_minutes)*60
    if not force:
        with SessionLocal() as db:
            state=db.get(State,'airtable_last_success')
            if state:
                try:
                    if time.time()-float(state.value)<seconds:
                        return {'status':'interval_not_elapsed','orders':0,'skipped':0}
                except (TypeError,ValueError):pass
    api=client or Airtable()
    try:
        tables=_tables(api.schema())
        if not all(k in tables for k in ('orders','items')):
            raise AirtableError('Missing required Airtable Orders or Order items table')
        maps={kind:_columns(kind,table) for kind,table in tables.items()}
        if not any(k in maps['orders'] for k in ('id','number')):
            raise AirtableError('Missing mapped Airtable order ID')
        if not any(k in maps['items'] for k in ('order_link','order_id')):
            raise AirtableError('Missing mapped order-item relation')
        data={kind:api.records(table['id'],max_pages) for kind,table in tables.items()}
        normalized,issues=build_orders(data['orders'],data['items'],
                         data.get('products',[]),data.get('customers',[]),maps)
        if data['orders'] and not normalized:
            raise AirtableError('No orders have matched line items; import refused')
        for raw in normalized:
            with SessionLocal.begin() as db:
                order=record_order(db,raw,source='airtable')
                db.add(Activity(order_id=order.id,actor='airtable',event='sync',
                      detail='Imported Airtable order without supplier dispatch'))
        with SessionLocal.begin() as db:
            stamp=db.get(State,'airtable_last_success')
            if stamp:stamp.value=str(time.time())
            else:db.add(State(key='airtable_last_success',value=str(time.time())))
        return {'status':'ok','orders':len(normalized),
                'skipped':issues['orders_without_items'],
                'unlinked_items':issues['orphan_items'],
                'source_counts':{k:len(v) for k,v in data.items()}}
    finally:
        if client is None:api.close()
