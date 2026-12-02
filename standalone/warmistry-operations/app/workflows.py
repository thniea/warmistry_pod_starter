from __future__ import annotations
import json,logging,time
from datetime import datetime,timezone,timedelta
from sqlalchemy import select,update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from .models import Order,Item,Job,Activity,Mapping,Event,State,User
from .db import SessionLocal
from .config import settings
from .dispatch_policy import policy
from .direct_fulfillment import PROVIDERS
from .rbac import allowed, lock_access_changes
from .source_routing import get_routes, source_for, observed_providers
from .staff_metrics import record_rework
from .team_accounts import session_user
from .providers import adapter,ProviderError,AmbiguousSend,normalize_status,normalize_shipments,validated_artworks,artwork_manifest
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
    if item.provider not in PROVIDERS:raise WorkflowError('Assign a supported fulfillment provider first.')
    validated_artworks(item)
    if not item.variant_id:raise WorkflowError('Missing provider variant ID')
    item.reviewed=True;item.review_signature=signature(item);item.reviewed_by=user_id
    db.add(Activity(order_id=item.order_id,actor=str(user_id),event='review',detail=f'QA approved item {item.shopify_id} [rework tracked]'))

def update_item_mapping(db:Session,item_id:int,fields:dict,user_id:int):
    item=db.get(Item,item_id)
    if not item:raise WorkflowError('Item not found')
    jobs=db.scalars(select(Job).where(Job.order_id==item.order_id)).all()
    if any(j.status!='ready' and j.provider in (item.provider,fields.get('provider',item.provider)) for j in jobs):
        raise WorkflowError('Provider job already released; changes must be reconciled outside this form')
    prior_provider = item.provider
    route = source_for(get_routes(db), item.sku)
    known_providers = {str(p).strip().lower() for p in (
        observed_providers(item.order).get(item.id), item.provider_hint,
        route.get('provider') if route and not route.get('changed') else None) if p}
    before = signature(item)
    allowed=['provider','catalog_id','product_id','variant_id','blueprint_id','print_provider_id','printarea_key','maker_location','product_location']
    for name in allowed:
        if name in fields:
            v=str(fields[name]).strip()[:250]
            if name=='provider' and v and v not in PROVIDERS:raise WorkflowError('Choose a supported fulfillment provider.')
            setattr(item,name,v)
    if 'designs_json' in fields:
        # Manual overrides require approved URL list and an explicit human re-review.
        arr=fields['designs_json'];arr=json.loads(arr) if isinstance(arr,str) else arr
        if not isinstance(arr,list) or len(arr)>10:raise WorkflowError('Design list must be an array (max 10)')
        from .ingestion import safe_http_url
        for x in arr:
            if not isinstance(x,dict) or not safe_http_url(x.get('url','')):raise WorkflowError('A design URL is invalid')
        item.designs_json=j(arr)
    # Rework is a material change after approval, not a repeat save of the same values.
    if before != signature(item):
        record_rework(db,item)
        item.reviewed=False;item.review_signature=''
    if (len(known_providers) == 1 and item.provider and item.provider != prior_provider
            and item.provider not in known_providers and 'conflict' not in known_providers):
        source = next(iter(known_providers))
        db.add(Activity(order_id=item.order_id, actor=str(user_id), event='provider_override',
                        detail=f'{source.capitalize()} → {item.provider.capitalize()} · SKU {item.sku}'))
    db.add(Activity(order_id=item.order_id,actor=str(user_id),event='mapping',detail=f'Updated provider mapping for {item.shopify_id}'))

def release_order(order_id:int,provider:str,actor_id:int, client=None, *, expected_mode='test', session_token=None):
    """Manual-only dispatch. Persist 'creating' + snapshot before external request.
    No retry after any network call of uncertain outcome.
    """
    if provider not in PROVIDERS:raise WorkflowError('Choose a supported fulfillment provider.')
    with SessionLocal.begin() as db:
        # Serialize the acceptance decision against policy changes and account revocations.
        lock_access_changes(db)
        rules = policy(db, lock=True)
        actor = db.get(User, actor_id, with_for_update=True, populate_existing=True)
        if not actor or not actor.active or not allowed(db, actor, 'dispatch_' + rules.mode):
            raise WorkflowError('You do not have permission to dispatch in this mode.')
        if session_token is not None and not session_user(db, actor_id, session_token):
            raise WorkflowError('Your session has expired. Sign in again.')
        if expected_mode != rules.mode:
            raise WorkflowError('The dispatch mode has changed. Reload the order and confirm the current mode.')
        if not rules.test_mode and not rules.live_enabled:
            raise WorkflowError('Live supplier submission disabled: ENABLE_LIVE_DISPATCH=true is required')
        if rules.test_mode and provider!='dreamship':
            raise WorkflowError('Live supplier creation is disabled in test mode.')
        order=db.get(Order,order_id,with_for_update=True)
        if not order:raise WorkflowError('Order not found')
        claim = claim_dispatch(db, order, provider, actor_id, rules, client)
    return finish_dispatch(*claim)


def claim_dispatch(db, order, provider, actor_id, rules, client=None, *, printify_consent=False):
    if provider == 'printify' and (not rules.live_enabled or not printify_consent):
        raise WorkflowError('A live Printify order requires explicit confirmation on the order page.')
    order_id = order.id
    check_shipping(order)
    items=group_items(order,provider)
    from .direct_fulfillment import check
    inspection = check(order, provider, db, actor_id=actor_id, rules=rules)
    if not inspection['ok']:
        raise WorkflowError('Direct provider preflight failed: '+', '.join(inspection['errors'])[:250])
    job=db.scalar(select(Job).where(Job.order_id==order_id,Job.provider==provider))
    if job and job.status!='ready':raise WorkflowError('Job already sent or awaiting reconciliation. Never send twice.')
    ref = order.dispatch_reference
    if not ref:
        raise WorkflowError('A Shopify order number is required for dispatch.')
    job = job or Job(order_id=order_id,provider=provider,status='ready')
    job.external_ref = Job.reference_key(provider,ref)
    db.add(job)
    try:
        db.flush()
    except IntegrityError as exc:
        raise WorkflowError(f'A dispatch already exists for {ref} at {provider}. Reconcile it before sending.') from exc
    # Never ship when already fully fulfilled (even if stale local QA)
    if order.fulfillment=='FULFILLED':raise WorkflowError('Order marked fulfilled in Shopify; investigate before dispatch')
    # Freeze the reviewed payload before committing the claim. Never reload mutable
    # Shopify data or rebuild signed artwork URLs after the job enters 'creating'.
    supplier = adapter(provider,client)
    if provider == 'dreamship':
        prepared = supplier.prepare_create(ref,order,items,test_mode=rules.test_mode)
    else:
        prepared = supplier.prepare_create(ref,order,items)
    snapshot={'order':{'shopify_id':order.shopify_id,'name':order.name,'customer_name':order.customer_name,
                       'customer_email':order.customer_email,'shipping':obj(order.shipping_json)},
              'items':[{'shopify_id':i.shopify_id,'title':i.title,'sku':i.sku,'quantity':i.remaining,
                        'designs':obj(i.designs_json,[]),'artwork':artwork_manifest(i),
                        'review_signature':i.review_signature,'provider':provider,
                        'variant_id':i.variant_id,'blueprint_id':i.blueprint_id,'print_provider_id':i.print_provider_id,
                        'printarea_key':i.printarea_key,'maker_location':i.maker_location,
                        'product_location':i.product_location} for i in items],
              'actor':actor_id,'test_order':rules.test_mode,
              'released_at':datetime.now(timezone.utc).isoformat()}
    submitted_body = prepared[-1]
    if isinstance(submitted_body, dict):
        snapshot['shipping_service'] = str(submitted_body.get('shipping_service') or submitted_body.get('shipping_method') or '')
    if provider == 'printify':
        snapshot['printify_production_consent'] = printify_consent
    # Atomic claim: competing workers cannot re-claim the same ready job.
    result=db.execute(update(Job).where(Job.id==job.id,Job.status=='ready').values(status='creating',submitted_snapshot=j(snapshot),updated_at=datetime.now(timezone.utc)))
    if result.rowcount!=1:raise WorkflowError('Job currently being processed')
    return job.id, order_id, provider, ref, actor_id, supplier, prepared


def finish_dispatch(job_id, order_id, provider, ref, actor_id, supplier, prepared):
    try:
        remote=supplier.send_create(*prepared)
        if not remote or not str(remote).strip() or len(str(remote))>200:
            raise AmbiguousSend('The provider did not return a valid order ID.')
    except Exception as ex:
        # A failed or incomplete response may follow real upstream creation.
        with SessionLocal.begin() as db:
            job=db.get(Job,job_id)
            job.status='uncertain';job.last_error=str(ex)[:500];job.needs_attention=True
            db.add(Activity(order_id=order_id,actor=str(actor_id),event='uncertain',detail=f'{provider}: reconcile external ref {ref}'))
        raise WorkflowError(f'The provider has not confirmed dispatch. Reconcile reference {ref} before continuing.') from ex
    with SessionLocal.begin() as db:
        j2=db.get(Job,job_id)
        if j2.status!='creating':raise WorkflowError('Job changed while provider call was running; reconcile')
        j2.remote_id=str(remote);j2.status='submitted';j2.raw_status='submitted';j2.updated_at=datetime.now(timezone.utc)
        db.add(Activity(order_id=order_id,actor=str(actor_id),event='dispatched',detail=f'{provider} remote_id {remote}'))
    if provider == 'merchize':
        from .merchize import release_import
        try:
            release_import(job_id, actor_id, supplier)
        except Exception:
            # The import is durable. Staff can verify it without repeating creation.
            logger.info('Merchize import %s requires production release review', job_id)
    return job_id

def apply_provider_status(job_id:int,raw_status:str,shipment_data:list|None,remote_id:str|None=None,source='poll',event_key=None,accepted_at=None,shipping_service=None):
    with SessionLocal.begin() as db:
        job=db.get(Job,job_id,with_for_update=True)
        if not job:return False
        if event_key:
            if db.scalar(select(Event.id).where(Event.key==event_key)):return False
            db.add(Event(key=event_key,source=source))
        if remote_id and str(remote_id)!=str(job.remote_id):
            raise WorkflowError('Provider order identifier does not match this job')
        if job.status in ('ready','creating','uncertain'):
            raise WorkflowError('Resolve order creation before processing status')
        new_status=normalize_status(raw_status)
        rank={'submitted':0,'accepted':1,'production':2,'partial':3,'shipped':4,'delivered':5}
        before=(job.status,job.raw_status,job.tracking_json,job.needs_attention)
        stale=new_status in rank and rank[new_status]<rank.get(job.status,-1)
        if job.status=='cancelled' and new_status!='cancelled':
            stale=True
        if raw_status and not stale:
            job.raw_status=str(raw_status)[:100]
            if new_status:
                job.status=new_status
            if new_status in ('cancelled','attention'):
                job.needs_attention=True
        from .fulfillment_times import capture, record_service
        if shipping_service:
            record_service(db, job.order_id, job.provider, shipping_service, source)
        capture(db, job.order_id, job.provider, {'accepted_at': accepted_at}, source=source)
        old=obj(job.tracking_json,[])
        merged={row['number']:row for row in old if row.get('number')}
        for shipment in normalize_shipments(shipment_data):
            current=merged.setdefault(shipment['number'],{'number':shipment['number'],'carrier':'','url':''})
            updates={key:value for key,value in shipment.items() if value}
            progress={'unknown':0,'pre_transit':1,'transit':2,'delivered':3}
            if progress.get(updates.get('status'),10)<progress.get(current.get('status'),0):
                updates.pop('status',None)
            capture(db, job.order_id, job.provider, shipment, shipment['number'], source)
            for key in ('carrier_accepted_at', 'delivered_at'):
                if key in current and key in updates:
                    updates[key] = min(current[key], updates[key])
            current.update(updates)
        job.tracking_json=j(list(merged.values()))
        job.updated_at=datetime.now(timezone.utc)
        if before!=(job.status,job.raw_status,job.tracking_json,job.needs_attention):
            db.add(Activity(order_id=job.order_id,actor=source,event='provider_update',
                            detail=f'{job.provider} · {job.raw_status} · {len(merged)} tracking'))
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
        if result.get('external_ref')!=job.supplier_reference:
            raise WorkflowError('The provider reference does not match the Warmistry dispatch record.')
        db.rollback()
    with SessionLocal.begin() as db:
        job=db.get(Job,job_id,with_for_update=True)
        if job.status!='uncertain':raise WorkflowError('Job changed while reconciling')
        job.remote_id=remote_id;job.status='submitted';job.needs_attention=False;job.last_error=''
        db.add(Activity(order_id=job.order_id,actor=str(actor_id),event='reconciled',detail=f'{job.provider} {remote_id}'))
    apply_provider_status(job_id,result['status'],result.get('shipments',[]),remote_id,'reconcile',accepted_at=result.get('accepted_at'), shipping_service=result.get('shipping_service'))

def poll_tracking(max_jobs=100,provider_client=None,providers=PROVIDERS,time_limit=None):
    """Called from cron; every tracked job is polled; never sends orders."""
    with SessionLocal.begin() as db:
        cutoff=datetime.now(timezone.utc)-timedelta(minutes=10)
        stale=db.scalars(select(Job).where(Job.status=='creating',Job.updated_at<cutoff)
                         .with_for_update(skip_locked=True)).all()
        for job in stale:
            job.status='uncertain'
            job.needs_attention=True
            job.last_error='Dispatch was interrupted. Reconcile the Warmistry reference with the provider.'
            db.add(Activity(order_id=job.order_id,actor='system',event='uncertain',detail=job.supplier_reference))
        ids=db.scalars(select(Job.id).where(Job.provider.in_(providers),Job.status.in_(['submitted','accepted','production','partial','shipped','attention']),Job.remote_id!='').order_by(Job.updated_at,Job.id).limit(max_jobs)).all()
    checked=0;errors=[]
    started=time.monotonic()
    for jid in ids:
        if time_limit is not None and time.monotonic()-started>=time_limit:
            break
        with SessionLocal() as db:job=db.get(Job,jid)
        try:
            result=adapter(job.provider,provider_client).get(job)
            if not result.get('remote_id') or str(result['remote_id'])!=job.remote_id:
                raise WorkflowError('Unverified supplier order identity')
            apply_provider_status(jid,result['status'],result.get('shipments'),result.get('remote_id'),'poll',accepted_at=result.get('accepted_at'), shipping_service=result.get('shipping_service'))
            checked+=1
        except Exception as e:
            # A missing provider API or temporary timeout must not erase previously stored tracking.
            with SessionLocal.begin() as db:
                db.execute(update(Job).where(Job.id==jid).values(updated_at=datetime.now(timezone.utc)))
            errors.append(f'job {jid}: {type(e).__name__}')
    return {'checked':checked,'errors':errors}

def poll_on_web_if_needed(provider_client=None):
    """Use the web service's existing credentials for the providers missing on cron."""
    available={'printway':bool(settings.printway_token),'dreamship':bool(settings.dreamship_token),'merchize':bool(settings.merchize_base and settings.merchize_token),'printify':bool(settings.printify_token and settings.printify_shop_id)}
    with SessionLocal.begin() as db:
        tick_row=db.get(State,'supplier_tracking_last_poll',with_for_update=True)
        if tick_row is None:
            return
        tick=obj(tick_row.value,{})
        stamp=tick.get('checked_at')
        providers=sorted(p for p,enabled in available.items() if enabled and tick.get(p+'_configured') is False)
        if not providers or not stamp or datetime.fromisoformat(stamp)<datetime.now(timezone.utc)-timedelta(minutes=15):
            return
        prior=db.get(State,'supplier_tracking_web_poll')
        report=obj(prior.value,{}) if prior else {}
        if report.get('worker_tick')==stamp:
            return
        report={'worker_tick':stamp,'providers':providers,'status':'polling'}
        db.merge(State(key='supplier_tracking_web_poll',value=j(report)))
    result=poll_tracking(max_jobs=300,provider_client=provider_client,providers=providers,time_limit=180)
    report.update(status='complete',checked=result['checked'],errors=len(result['errors']),
                  checked_at=datetime.now(timezone.utc).isoformat())
    with SessionLocal.begin() as db:
        row=db.get(State,'supplier_tracking_web_poll',with_for_update=True)
        if row and obj(row.value,{}).get('worker_tick')==stamp:
            row.value=j(report)
    logging.getLogger('uvicorn.error').info('supplier_tracking_web_poll %s',j(report))
    return report
