"""Shopify custom-app client credentials for a store in the same organization."""
from __future__ import annotations
import time,httpx,logging,re
from urllib.parse import quote
from .config import settings
from .ingestion import record_order, enrich_teeinblue, parse_date
from .models import State,Activity
from .db import SessionLocal
from sqlalchemy import select
logger=logging.getLogger(__name__)
class ShopifyError(Exception):
    def __init__(self,message,http_status=None,oauth_code=None):
        super().__init__(message)
        self.http_status = http_status
        self.oauth_code = oauth_code


ORDER_FIELDS='''id name createdAt updatedAt cancelledAt note displayFinancialStatus displayFulfillmentStatus email phone
test netPaymentSet { shopMoney { amount currencyCode } }
currentTotalPriceSet { shopMoney { amount currencyCode } }
customAttributes { key value }
customer { id displayName defaultEmailAddress { emailAddress } defaultPhoneNumber { phoneNumber } }
shippingAddress { name firstName lastName address1 address2 city province provinceCode zip country countryCodeV2 phone }
lineItems(first:100,after:$lineAfter) { nodes { id title sku variantTitle currentQuantity unfulfilledQuantity discountedUnitPriceAfterAllDiscountsSet { shopMoney { amount currencyCode } } customAttributes { key value } } pageInfo { hasNextPage endCursor } }'''

class Shopify:
    def __init__(self,client=None):self.http=client or httpx.Client(timeout=25);self._token=None;self._expires=0
    def _credentials(self):
        s=settings
        if s.order_source != 'shopify':
            raise ShopifyError('Direct Shopify access is disabled for this order source.')
        if not s.shop_domain.endswith('.myshopify.com') or not (s.shopify_admin_api_access_token or (s.shopify_client_id and s.shopify_client_secret)):
            raise ShopifyError('Configure SHOPIFY_SHOP_DOMAIN and either SHOPIFY_ADMIN_API_ACCESS_TOKEN or both SHOPIFY_CLIENT_ID and SHOPIFY_CLIENT_SECRET')
    def token(self):
        self._credentials()
        if settings.shopify_admin_api_access_token:
            # Legacy admin-created custom app: fixed token, never sent to token endpoint.
            return settings.shopify_admin_api_access_token
        if self._token and time.monotonic()<self._expires:return self._token
        url=f'https://{settings.shop_domain}/admin/oauth/access_token'
        r=self.http.post(url,data={'grant_type':'client_credentials','client_id':settings.shopify_client_id,'client_secret':settings.shopify_client_secret})
        if r.status_code != 200:
            # Only retain a known OAuth error identifier and HTTP status; never log raw response text.
            safe_codes = ('shop_not_permitted','app_not_installed','invalid_client','invalid_grant',
                          'invalid_request','unsupported_grant_type','access_denied')
            raw = r.text[:1500].lower()
            error_code = next((code for code in safe_codes if re.search(r'(?<![a-z_])'+code+r'(?![a-z_])',raw)), 'unclassified')
            raise ShopifyError('Shopify client credentials rejected',http_status=r.status_code,oauth_code=error_code)
        result=r.json()
        if not result.get('access_token'):raise ShopifyError('Shopify did not return an access token')
        self._token=result['access_token'];self._expires=time.monotonic()+max(30,int(result.get('expires_in',86400))-180)
        return self._token
    def graph(self,query,variables=None):
        url=f'https://{settings.shop_domain}/admin/api/{settings.shopify_api_version}/graphql.json'
        try:r=self.http.post(url,json={'query':query,'variables':variables or {}},headers={'X-Shopify-Access-Token':self.token()})
        except httpx.HTTPError as e:raise ShopifyError('Shopify transport error') from e
        if r.status_code!=200:raise ShopifyError(f'Shopify HTTP {r.status_code}')
        result=r.json()
        if result.get('errors'):raise ShopifyError('Shopify GraphQL error: '+str(result['errors'])[:500])
        return result.get('data') or {}
    def order(self,gid):
        nodes=[];after=None;updated=None
        for _ in range(100):
            q='query($id:ID!,$lineAfter:String){order(id:$id){'+ORDER_FIELDS+'}}'
            d=self.graph(q,{'id':gid,'lineAfter':after}).get('order')
            if not d:return None
            if updated and updated!=d['updatedAt']:raise ShopifyError('Order changed during pagination; retry sync')
            updated=d['updatedAt'];nodes.extend(d['lineItems']['nodes'])
            if not d['lineItems']['pageInfo']['hasNextPage']:
                d['lineItems']['nodes']=nodes;return d
            after=d['lineItems']['pageInfo']['endCursor']
        raise ShopifyError('Order exceeds supported pagination; no partial ingestion')
    def list_order_ids(self,after=None,since=None):
        filter='status:any'
        if since:filter+=' AND updated_at:>='+since
        q='query($after:String,$filter:String){orders(first:25,after:$after,query:$filter,sortKey:UPDATED_AT){nodes{id}pageInfo{hasNextPage endCursor}}}'
        d=self.graph(q,{'after':after,'filter':filter})['orders']
        return [v['id'] for v in d['nodes']],d['pageInfo']['endCursor'] if d['pageInfo']['hasNextPage'] else None


def sync_orders(shopify=None,max_pages=40):
    """Idempotent pages with resumable cursor, bounded per cron run.
    No provider dispatch is called from this path.
    """
    from datetime import datetime,timedelta,timezone
    shopify=shopify or Shopify()
    with SessionLocal() as db:
        state=db.get(State,'shopify_cursor');after=state.value if state else ''
        mark=db.get(State,'shopify_since')
        since=mark.value if mark else ''
    count=0
    for _ in range(max_pages):
        gids,cursor=shopify.list_order_ids(after or None,since or None)
        for gid in gids:
            row=shopify.order(gid)
            if not row:continue
            tib=None
            if settings.teeinblue_api_key and settings.teeinblue_order_url_template:
                try:tib=fetch_teeinblue_order(gid)
                except Exception as e:logger.warning('Teeinblue enrichment failed, preserving Shopify values: %s',type(e).__name__)
            with SessionLocal.begin() as db:
                order=record_order(db,row)
                if isinstance(tib,dict):enrich_teeinblue(db,order,tib)
                db.add(Activity(order_id=order.id,actor='shopify',event='sync',detail='Imported or updated order'))
                count+=1
        with SessionLocal.begin() as db:
            cursor_state=db.get(State,'shopify_cursor')
            if not cursor_state:db.add(State(key='shopify_cursor',value=cursor or ''))
            else:cursor_state.value=cursor or ''
            if not cursor:
                # Overlap by 5 minutes in the next run to tolerate delayed Teeinblue render links.
                newmark=(datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat(timespec='seconds')
                s=db.get(State,'shopify_since')
                if not s:db.add(State(key='shopify_since',value=newmark))
                else:s.value=newmark
        if not cursor:break
        after=cursor
    return count

def fetch_teeinblue_order(shopify_gid:str,client=None):
    """Optional seller API enrichment; requires verified endpoint template.
    Teeinblue public API exists, but partner API documentation is a different API.
    """
    template=settings.teeinblue_order_url_template
    if not template or not settings.teeinblue_api_key:return None
    if not template.startswith('https://api.teeinblue.com/'):
        raise ShopifyError('Teeinblue API endpoint must be vendor-confirmed api.teeinblue.com HTTPS path')
    url=template.replace('{order_id}',quote(shopify_gid,safe='')).replace('{shop}',quote(settings.shop_domain,safe=''))
    if '{' in url or '}' in url:raise ShopifyError('Invalid Teeinblue API template placeholders')
    http=client or httpx.Client(timeout=20,follow_redirects=False)
    r=http.get(url,headers={'Authorization':'Bearer '+settings.teeinblue_api_key})
    if r.status_code!=200:raise ShopifyError('Teeinblue seller API HTTP '+str(r.status_code))
    return r.json()


def sync_single_order(gid,shopify=None):
    shopify=shopify or Shopify();raw=shopify.order(gid)
    if not raw:return False
    with SessionLocal.begin() as db:
        order=record_order(db,raw)
    return True
