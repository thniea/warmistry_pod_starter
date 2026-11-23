from __future__ import annotations
import hashlib,json,uuid,logging,os
from datetime import datetime,timezone
from sqlalchemy import select,update
from sqlalchemy.orm import Session
from .models import Order,Item,Job,Activity,Mapping
from .db import SessionLocal
from .config import settings
from .providers import adapter,ProviderError,AmbiguousSend,normalize_status,normalize_shipments,validated_artworks
from .ingestion import obj,j,signature
logger=logging.getLogger(__name__)
class WorkflowError(Exception):pass

def check_shipping(order):
    sh=obj(order.shipping_json)
    required=['address1','city','zip']
    missing=[x for x in required if not sh.get(x)]
    if not (sh.get('countryCodeV2') or sh.get('country_code') or sh.get('country')):missing+=['country']
    if missing:raise WorkflowError('Missing shipping fields: '+', '.join(missing))
    if order.cancelled:raise WorkflowError('Cancelled order cannot dispatch')
    if order.payment.upper()!='PAID':raise WorkflowError('Only paid orders can dispatch')
    return sh

def group_items(order,provider):
    lines=[x for x in order.items if x.provider==provider and x.remaining>0]
    if not lines:raise WorkflowError('No remaining line items mapped to '+provider)
    for i in lines:
        if not i.reviewed or i.review_signature!=signature(i):
            raise WorkflowError(f'SKU {i.sku}: design and mapping must be re-reviewed')
        validated_artworks(i)
        if not i.variant_id:raise WorkflowError(f'SKU {i.sku}: provider variant is missing')
    return lines

def review_item(db:Session,item_id:int,user_id:int):
    item=db.get(Item,item_id)
    if not item:raise WorkflowError('Item not found')
    job=db.scalar(select(Job).where(Job.order_id==item.order_id,Job.provider==item.provider))
    if job and job.status!='ready':raise WorkflowError('Already dispatched; supplier order must be reconciled')
    if item.provider not in ('printway','dreamship'):raise WorkflowError('Assign Printway or Dreamship first; Printify is retired for new fulfillments')
    validated_artworks(item)
    if not item.variant_id:raise WorkflowError('Missing provider variant ID')
    item.reviewed=True;item.review_signature=signature(item);item.reviewed_by=user_id
    db.add(Activity(order_id=item.order_id,actor=str(user_id),event='review',detail=f'QA approved item {item.shopify_id}'))

def update_item_mapping(db:Session,item_id:int,fields:dict,user_id:int):
    item=db.get(Item,item_id)
    if not item:raise WorkflowError('Item not found')
    jobs=db.scalars(select(Job).where(Job.order_id==item.order_id)).all()
    if any(j.status!='ready' and j.provider in (item.provider,fields.get('provider',item.provider)) for j in jobs):
        raise WorkflowError('Provider job already released; changes must be reconciled outside this form')
    allowed=['provider','catalog_id','product_id','variant_id','blueprint_id','print_provider_id','printarea_key','maker_location','product_location']
    for name in allowed:
        if name in fields:
            v=str(fields[name]).strip()[:250]
            if name=='provider' and v not in ('','printway','dreamship'):raise WorkflowError('Printify is retired; choose Printway or Dreamship')
            setattr(item,name,v)
    if 'designs_json' in fields:
        # Manual overrides require approved URL list and an explicit human re-review.
        arr=fields['designs_json'];arr=json.loads(arr) if isinstance(arr,str) else arr
        if not isinstance(arr,list) or len(arr)>10:raise WorkflowError('Design list must be an array (max 10)')
        from .ingestion import safe_http_url
        for x in arr:
            if not isinstance(x,dict) or not safe_http_url(x.get('url','')):raise WorkflowError('A design URL is invalid')
        item.designs_json=j(arr)
    item.reviewed=False;item.review_signature=''
    db.add(Activity(order_id=item.order_id,actor=str(user_id),event='mapping',detail=f'Updated provider mapping for {item.shopify_id}'))

def release_order(order_id:int,provider:str,actor_id:int, client=None):
    """Manual-only dispatch. Persist 'creating' + snapshot before external request.
    No retry after any network call of uncertain outcome.
    """
    if provider not in ('printway','dreamship'):raise WorkflowError('Printify direct dispatch is disabled; only Printway and Dreamship are supported')
    with SessionLocal.begin() as db:
        order=db.get(Order,order_id,with_for_update=True)
        if not order:raise WorkflowError('Order not found')
        check_shipping(order)
        items=group_items(order,provider)
        if client is None:
            from .direct_fulfillment import check, live_dispatch_enabled
            inspection=check(order,provider,db)
            if not inspection['ok']:
                raise WorkflowError('Direct provider preflight failed: '+', '.join(inspection['errors'])[:250])
            # Independent live dispatch kill switch. Changing PROVIDER_TEST_MODE alone
            # is not enough to allow a paid production order.
            if not settings.provider_test_mode and not live_dispatch_enabled():
                raise WorkflowError('Live supplier submission disabled: ENABLE_LIVE_DISPATCH=true is required')
            if provider=='printify' and not settings.provider_test_mode and os.getenv('PRINTIFY_MANUAL_APPROVAL_CONFIRMED','').lower()!='true':
                raise WorkflowError('Printify Order Approval must be set to Manual and explicitly confirmed')
        job=db.scalar(select(Job).where(Job.order_id==order_id,Job.provider==provider))
        if job and job.status!='ready':raise WorkflowError('Job already sent or awaiting reconciliation. Never send twice.')
        if not job:
            job=Job(order_id=order_id,provider=provider,status='ready',external_ref='WM-'+uuid.uuid4().hex)
            db.add(job);db.flush()
        # Local preflight runs before the job is claimed and before any outbound
        # request; missing integration credentials must be a fixable validation
        # error, not an ambiguous paid supplier order.
        if settings.provider_test_mode and provider!='dreamship' and client is None:
            raise WorkflowError('Live supplier creation is disabled in PROVIDER_TEST_MODE')
        if client is None:
            if provider=='printify' and not (settings.printify_token and settings.printify_shop_id):
                raise WorkflowError('Printify token and Shop ID are required')
            if provider=='dreamship' and not settings.dreamship_token:
                raise WorkflowError('Dreamship API key is required')
            if provider=='printway':
                from .providers import Printway
                if not settings.printway_token:raise WorkflowError('Printway access token is required')
                Printway.configured_path('PRINTWAY_CREATE_PATH')
        # Never ship when already fully fulfilled (even if stale local QA)
        if order.fulfillment=='FULFILLED':raise WorkflowError('Order marked fulfilled in Shopify; investigate before dispatch')
        snapshot={'order':{'shopify_id':order.shopify_id,'name':order.name,'customer_name':order.customer_name,
                           'customer_email':order.customer_email,'shipping':obj(order.shipping_json)},
                  'items':[{'shopify_id':i.shopify_id,'title':i.title,'sku':i.sku,'quantity':i.remaining,
                            'designs':obj(i.designs_json,[]),'review_signature':i.review_signature,'provider':provider,
                            'variant_id':i.variant_id,'blueprint_id':i.blueprint_id,'print_provider_id':i.print_provider_id,
                            'printarea_key':i.printarea_key,'maker_location':i.maker_location,
                            'product_location':i.product_location} for i in items],
                  'actor':actor_id,'released_at':datetime.now(timezone.utc).isoformat()}
        # Atomic claim: competing workers cannot re-claim the same ready job.
        result=db.execute(update(Job).where(Job.id==job.id,Job.status=='ready').values(status='creating',submitted_snapshot=j(snapshot),updated_at=datetime.now(timezone.utc)))
        if result.rowcount!=1:raise WorkflowError('Job currently being processed')
        job_id=job.id;ref=job.external_ref
    # Validate adapter request before actual provider request. A production release is a paid action.
    # Mocked provider client is used in tests; no real provider is contacted on startup/sync.
    with SessionLocal() as db:
        job=db.get(Job,job_id);order=db.get(Order,order_id)
        items=[i for i in order.items if i.provider==provider and i.remaining>0]
        try:
            if settings.provider_test_mode and provider!='dreamship' and client is None:
                raise ProviderError('Live API creation disabled in PROVIDER_TEST_MODE. Use Dreamship test orders or turn test mode off after approval.')
            remote=adapter(provider,client).create(ref,order,items)
        except Exception as ex:
            # Even HTTP 4xx may hide partial upstream side effects. Do not reset ready automatically.
            with SessionLocal.begin() as db2:
                j2=db2.get(Job,job_id);j2.status='uncertain';j2.last_error=str(ex)[:500];j2.needs_attention=True
                db2.add(Activity(order_id=order_id,actor='system',event='uncertain',detail=f'{provider}: reconcile external ref {ref}'))
            raise WorkflowError(str(ex)) from ex
    with SessionLocal.begin() as db:
        j2=db.get(Job,job_id)
        if j2.status!='creating':raise WorkflowError('Job changed while provider call was running; reconcile')
        j2.remote_id=str(remote);j2.status='submitted';j2.raw_status='submitted';j2.updated_at=datetime.now(timezone.utc)
        db.add(Activity(order_id=order_id,actor=str(actor_id),event='dispatched',detail=f'{provider} remote_id {remote}'))
    return job_id

def apply_provider_status(job_id:int,raw_status:str,shipment_data:list|None,remote_id:str|None=None,source='poll'):
    with SessionLocal.begin() as db:
        job=db.get(Job,job_id)
        if not job:return False
        if remote_id and job.remote_id and str(remote_id)!=str(job.remote_id):
            raise WorkflowError('Provider order identifier does not match this job')
        if job.status in ('creating','uncertain'):
            # Preserve ambiguous states until an operator reconciles explicit provider order identity.
            raise WorkflowError('Resolve uncertain creation before processing status')
        new_status=normalize_status(raw_status)
        rank={'ready':0,'submitted':1,'production':2,'shipped':3}
        if new_status in rank and rank[new_status]>=rank.get(job.status,-1):job.status=new_status
        if new_status=='attention':job.needs_attention=True
        new_shipments=normalize_shipments(shipment_data)
        old=obj(job.tracking_json,[])
        merged={x['number']:x for x in old if x.get('number')}
        merged.update({x['number']:x for x in new_shipments if x['number']})
        if new_shipments and job.status not in ('creating','uncertain'):job.status='shipped'
        job.raw_status=raw_status;job.tracking_json=j(list(merged.values()));job.updated_at=datetime.now(timezone.utc)
        db.add(Activity(order_id=job.order_id,actor=source,event='provider_update',detail=f'{job.provider}: {raw_status}; {len(merged)} tracking'))
    return True

def reconcile(job_id:int,remote_id:str,actor_id:int):
    if not remote_id or len(remote_id)>200:raise WorkflowError('Invalid remote ID')
    # Keep the candidate ID *only in an uncommitted session* until the
    # upstream provider confirms it. A failed lookup must not alter the job.
    with SessionLocal() as db:
        job=db.get(Job,job_id)
        if not job or job.status!='uncertain':raise WorkflowError('Only uncertain jobs can be reconciled')
        job.remote_id=remote_id
        result=adapter(job.provider).get(job)
        if str(result.get('remote_id'))!=remote_id:raise WorkflowError('Provider returned mismatching remote ID')
        db.rollback()
    with SessionLocal.begin() as db:
        job=db.get(Job,job_id)
        if job.status!='uncertain':raise WorkflowError('Job changed while reconciling')
        job.remote_id=remote_id;job.status='submitted';job.needs_attention=False;job.last_error=''
        db.add(Activity(order_id=job.order_id,actor=str(actor_id),event='reconciled',detail=f'{job.provider} {remote_id}'))
    apply_provider_status(job_id,result['status'],result.get('shipments',[]),remote_id,'reconcile')

def poll_tracking(max_jobs=100,provider_client=None):
    """Called from cron; every tracked job is polled; never sends orders."""
    with SessionLocal() as db:
        ids=[id for (id,) in db.execute(select(Job.id).where(Job.status.in_(['submitted','production','shipped']),Job.remote_id!='').order_by(Job.updated_at).limit(max_jobs))]
    checked=0;errors=[]
    for jid in ids:
        with SessionLocal() as db:job=db.get(Job,jid)
        try:
            result=adapter(job.provider,provider_client).get(job)
            apply_provider_status(jid,result['status'],result.get('shipments'),result.get('remote_id'),'poll')
            checked+=1
        except Exception as e:
            # A missing provider API or temporary timeout must not erase previously stored tracking.
            errors.append(f'job {jid}: {str(e)[:150]}')
    return {'checked':checked,'errors':errors}
