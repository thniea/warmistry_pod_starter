from __future__ import annotations
import base64,hashlib,hmac,os,re,secrets,json,logging,threading
from datetime import date,datetime,timezone
from . import provider_performance, performance_routes
from . import order_readiness
from .order_status import current_status
from pathlib import Path
from typing import Annotated
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError,VerificationError
from fastapi import BackgroundTasks,FastAPI,Request,Form,File,UploadFile,HTTPException,Depends
from fastapi.responses import HTMLResponse,RedirectResponse,JSONResponse,Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import select,func
from starlette.middleware.sessions import SessionMiddleware
from .config import settings,check_production
from . import rbac, team_accounts, team_routes, dispatch_policy, provider_workspace
from .staff_metrics import record_rework
from .contact_visibility import contact_text
from .customer_export import export_customers_csv
from .db import SessionLocal,initialize
from .models import User,Customer,Order,Item,Mapping,Job,Event,Activity,State,DirectSku,ArtworkOverride,TeeinblueFulfillment
from .ingestion import obj,j,record_order,enrich_teeinblue,signature,review_form_signature
from .workflows import review_item,update_item_mapping,reconcile,poll_tracking,WorkflowError
from .shopify import Shopify,sync_orders,fetch_teeinblue_order,ShopifyError
from .airtable import sync_airtable,describe,AirtableError
from .providers import normalize_shipments,ProviderError
from .ui_text import activity_detail, customer_display_name, personalization_label, system_error
from .tracking import drawer_shipments, usps_label
from . import ai_artwork, customer_workspace, order_detail, order_actions
from .order_list import drawer_context, listing, variant_chips
from .artwork_download import attachment, download_key, find_source, stream_original
from .dashboard_sales import dashboard_sales, OrderPeriod, PERIODS, PeriodError
from .artwork_gallery import design_cards, edit_lock
from .teeinblue_crosswalk import parse_shopify_campaign_sku
from .source_routing import (REPORT, catalog_names, directory, get_routes, source_for,
                             observed_providers, store_directory, reconcile_orders)
from .direct_fulfillment import PROVIDERS as DIRECT_PROVIDERS, check as direct_preflight

log=logging.getLogger(__name__)
app=FastAPI(title='Warmistry Operations',docs_url=None,redoc_url=None,openapi_url=None)
check_production()
app.add_middleware(SessionMiddleware,secret_key=settings.secret_key or secrets.token_urlsafe(64),
                   session_cookie='wm_session',max_age=60*60*8,same_site='lax',https_only=settings.environment=='production')
root=Path(__file__).resolve().parent
app.mount('/static',StaticFiles(directory=root/'static'),name='static')
templates=Jinja2Templates(directory=str(root/'templates'))
templates.env.globals['usps_label'] = usps_label
templates.env.globals['current_status'] = current_status
templates.env.filters['contact_text'] = contact_text
templates.env.filters['activity_detail'] = activity_detail
templates.env.filters['customer_display_name'] = customer_display_name
templates.env.filters['personalization_label'] = personalization_label
templates.env.filters['system_error'] = system_error
templates.env.filters['download_key'] = download_key
templates.env.filters['variant_chips'] = variant_chips


def connection_time(stamp):
    if not isinstance(stamp,str) or not stamp:
        return '—'
    try:
        return customer_workspace.when(datetime.fromisoformat(stamp.replace('Z','+00:00')))
    except (ValueError, OverflowError):
        return '—'


templates.env.filters['connection_time'] = connection_time

templates.env.globals['tib_status_labels'] = {
    'unknown': 'Unknown', 'pending': 'Pending', 'ready': 'Ready',
    'sent': 'Sent to provider', 'partial': 'Partially fulfilled',
    'fulfilled': 'Fulfilled', 'cancelled': 'Cancelled',
    'generating': 'Generating files', 'partially_generating': 'Generating some files',
    'paused': 'Paused', 'partially_paused': 'Partially paused',
    'partially_ready': 'Partially ready', 'sending': 'Sending to provider',
    'partially_sending': 'Partially sending', 'partially_sent': 'Partially sent to provider',
    'error': 'Processing error', 'partially_error': 'Some items have errors',
    'missing': 'Missing personalization', 'customized': 'Personalized',
    'not_eligible': 'Ineligible for fulfillment', 'restocked': 'Restocked',
}
ph=PasswordHasher()
tracking_stop=threading.Event()

def scheduled_web_tracking():
    from .workflows import poll_on_web_if_needed
    while not tracking_stop.is_set():
        try:
            poll_on_web_if_needed()
        except Exception as exc:
            log.warning('Supplier tracking poll interrupted: %s',type(exc).__name__)
        tracking_stop.wait(30)

@app.on_event('shutdown')
def stop_scheduled_tracking():
    tracking_stop.set()

@app.on_event('startup')
def startup():
    initialize()
    with SessionLocal.begin() as db:
        migrated = team_accounts.migrate_staff_roles(db)
    if migrated:
        logging.getLogger('uvicorn.error').info('Staff rollout: %d accounts assigned Order reviewer.', migrated)
    if settings.environment=='production' and (settings.printway_token or settings.dreamship_token or settings.merchize_token):
        tracking_stop.clear()
        threading.Thread(target=scheduled_web_tracking,daemon=True,name='supplier-status-poll').start()
        threading.Thread(target=order_readiness.run_checks,args=(tracking_stop,),daemon=True,name='order-readiness').start()
    # Explicit read-only operator diagnostic; no order writes or secret logging.
    from .provider_readonly_probe import run_readonly_provider_probes
    run_readonly_provider_probes()
    from .provider_catalog_audit import run_readonly_catalog_audit
    run_readonly_catalog_audit()
    # Opt-in read-only diagnostic. Never log customer content or credentials.
    if settings.order_source == 'shopify' and os.getenv('SHOPIFY_PREFLIGHT_ON_BOOT','').lower()=='true':
        from .preflight import run_shopify_preflight
        threading.Thread(target=run_shopify_preflight,daemon=True,name='shopify-preflight').start()
    if settings.admin_email and settings.admin_password_hash:
        with SessionLocal.begin() as db:
            u=db.scalar(select(User).where(User.email==settings.admin_email.lower()))
            if not u:db.add(User(email=settings.admin_email.lower(),name='Admin',password_hash=settings.admin_password_hash,role='admin'))

@app.middleware('http')
async def security_headers(request:Request,call_next):
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='strict-origin-when-cross-origin'
    response.headers['Cache-Control']='no-store'
    response.headers['Content-Security-Policy']="default-src 'self'; img-src 'self' https: data: blob:; style-src 'self'; script-src 'self'; form-action 'self'; base-uri 'self'; frame-ancestors 'none'"
    response.headers['X-Frame-Options']='DENY'
    if settings.environment=='production':response.headers['Strict-Transport-Security']='max-age=31536000; includeSubDomains'
    return response

def redirect(to,notice=None):
    if notice:
        from urllib.parse import quote
        to+=(('&' if '?' in to else '?')+'notice='+quote(notice[:250]))
    return RedirectResponse(to,status_code=303)

def get_db():
    with SessionLocal() as db:yield db

def current_user(request:Request,db:Session=Depends(get_db)):
    user = team_accounts.session_user(db, request.session.get('uid'), request.session.get('sid'))
    if user:
        request.state.permissions = rbac.matrix(db)[rbac.normalize_role(user.role)]
        request.state.dispatch_policy = dispatch_policy.policy(db)
    return user


def require_user(u:User|None=Depends(current_user)):
    if not u:
        raise HTTPException(401, detail='Sign in required')
    return u


def permit(*permissions):
    def check(request:Request, user:User=Depends(require_user)):
        if not request.state.permissions.intersection(permissions):
            raise HTTPException(403, detail='Your role does not have permission for this action.')
        return user
    return check


require_admin = permit('staff_admin')


def csrf_token(request:Request):
    if 'csrf' not in request.session:request.session['csrf']=secrets.token_urlsafe(32)
    return request.session['csrf']

def guard(request:Request,csrf:str=Form('')):
    origin=request.headers.get('Origin')
    if origin and origin!=(settings.public_url if settings.environment=='production' else str(request.base_url).rstrip('/')):
        # Reverse proxies must set trusted forwarded origin; never accept cross-site form POST.
        raise HTTPException(status_code=403,detail='Cross-origin form refused')
    if not csrf or not hmac.compare_digest(str(request.session.get('csrf','')),csrf):
        raise HTTPException(status_code=403,detail='CSRF verification failed')
    return True

def render(request:Request,name:str,context:dict,u=None,status_code=200):
    permissions = getattr(request.state, 'permissions', set())
    policy = getattr(request.state, 'dispatch_policy', None)
    return templates.TemplateResponse(request,name,{
        'can':permissions.__contains__, 'dispatch_policy':policy,
        'role_label':rbac.ROLES.get(rbac.normalize_role(u.role), 'Unknown role') if u else '',
        'user':u,'csrf':csrf_token(request),'notice':request.query_params.get('notice',''),
        'test_mode':policy.test_mode if policy else settings.provider_test_mode,'config':settings,'obj':obj,**context},status_code=status_code)

@app.get('/healthz')
def healthz():return {'status':'ok','service':'warmistry-operations'}

@app.get('/login',response_class=HTMLResponse)
def login_get(request:Request,u=Depends(current_user)):
    if u:return redirect('/')
    return render(request,'login.html',{'error':''})

@app.post('/login')
def login_post(request:Request,email:str=Form(''),password:str=Form(''),csrf:str=Form(''),db:Session=Depends(get_db)):
    guard(request,csrf)
    normalized_email=email.strip().lower()
    limiter_key='login:'+hashlib.sha256((normalized_email+':'+(request.client.host if request.client else '')).encode()).hexdigest()
    attempt=db.get(State,limiter_key)
    now=datetime.now(timezone.utc).timestamp()
    try:record=json.loads(attempt.value) if attempt else {'count':0,'start':now}
    except ValueError:record={'count':0,'start':now}
    if now-record.get('start',now)>900:record={'count':0,'start':now}
    if record.get('count',0)>=5:return render(request,'login.html',{'error':'Too many failed sign-in attempts. Try again in 15 minutes.'},status_code=429)
    user=db.scalar(select(User).where(User.email==normalized_email,User.active.is_(True)))
    success=False
    if user:
        try:success=ph.verify(user.password_hash,password)
        except (VerifyMismatchError,VerificationError,ValueError):pass
    if not success:
        if not attempt:db.add(State(key=limiter_key,value=json.dumps({'count':record['count']+1,'start':record['start']})))
        else:attempt.value=json.dumps({'count':record['count']+1,'start':record['start']})
        db.commit()
        return render(request,'login.html',{'error':'Incorrect email or password.'},status_code=401)
    try:
        sid = team_accounts.start_session(db, user, request.client.host if request.client else '',
                                          request.headers.get('user-agent', ''))
        if attempt:
            db.delete(attempt)
        db.commit()
    except team_accounts.AccountError:
        db.rollback()
        return render(request,'login.html',{'error':'Sign-in details changed. Sign in again.'},status_code=401)
    request.session.clear()
    request.session.update(uid=user.id, sid=sid)
    csrf_token(request)
    return redirect('/')

@app.post('/logout')
def logout(request:Request,_=Depends(guard),db:Session=Depends(get_db)):
    team_accounts.end_session(db, request.session.get('uid'), request.session.get('sid'))
    db.commit()
    request.session.clear()
    return redirect('/login')

@app.get('/',response_class=HTMLResponse)
def dashboard(request:Request, period:str='month', start:str='', end:str='',
              u:User=Depends(require_user), db:Session=Depends(get_db)):
    if 'reports' not in request.state.permissions:
        return redirect('/orders')
    context = dict(periods=PERIODS, period=period, start=start, end=end)
    try:
        report = dashboard_sales(db, period, start=start, end=end)
    except PeriodError as exc:
        return render(request, 'dashboard.html', {**context, 'range_error': str(exc)}, u, status_code=422)
    return render(request, 'dashboard.html', {**context, 'period': report['period'], 'sales': report,
                  'deadline_watch':provider_performance.overview_risks(db,datetime.now(timezone.utc))}, u)

def log_contact_view(db, user, detail, order_id=None):
    db.add(Activity(actor=str(user.id), event='customer_data_viewed', detail=detail, order_id=order_id))
    db.commit()


@app.get('/orders',response_class=HTMLResponse)
def orders_page(request:Request, q:str='', status:str='', page:int=1, provider:str='', stage:str='',
                start:date|None=None, end:date|None=None,
                u:User=Depends(require_user), db:Session=Depends(get_db)):
    show_contacts = 'customer_contact' in request.state.permissions
    if (start is None) != (end is None) or (start and start > end):
        raise HTTPException(status_code=422, detail='Choose both order dates in chronological order.')
    window = OrderPeriod('custom', start, end) if start else None
    page_data = listing(db, q, status, provider, stage, page, search_email=show_contacts, window=window)
    if show_contacts and any(row['order'].customer_email for row in page_data['rows']):
        log_contact_view(db, u, f'Viewed order directory page {page_data["page"]}.')
    return render(request, 'orders.html', page_data, u)

@app.get('/orders/{order_id}',response_class=HTMLResponse)
def order_page(order_id:int,request:Request,preview:bool=False,u:User=Depends(require_user),db:Session=Depends(get_db)):
    o=db.get(Order,order_id)
    if not o:raise HTTPException(status_code=404)
    skus=[i.sku for i in o.items if i.sku]
    mappings={row.shopify_sku:row for row in db.scalars(select(DirectSku).where(DirectSku.shopify_sku.in_(skus)))}
    drafts={sku:row for sku,row in mappings.items() if not row.confirmed}
    directory_routes = get_routes(db)
    routes={sku:source_for(directory_routes,sku) or {} for sku in skus}
    galleries={item.id:design_cards(item,routes.get(item.sku),mappings.get(item.sku)) for item in o.items}
    if 'customer_contact' in request.state.permissions:
        log_contact_view(db, u, 'Viewed order contacts.', order_id=o.id)
    if preview:
        return render(request, 'order_drawer.html', {'order': o, 'galleries': galleries,
                          'customer': db.get(Customer, o.customer_id) if o.customer_id else None,
                          **drawer_context(db, o), 'shipments': drawer_shipments(o), 'order_sources': observed_providers(o),
                          'edit_lock': edit_lock, 'preview_only': True}, u)
    inspections={p:direct_preflight(o,p,db,actor_id=u.id) for p in DIRECT_PROVIDERS}
    return render(request,'order.html',{'order':o, 'timing': performance_routes.order_context(db,o.id),
                                       'timing_kinds': performance_routes.KINDS, 'native_names': provider_performance.NAMES, **drawer_context(db, o),
                                       **order_detail.page_context(db,o,inspections,galleries),
                                       'providers':DIRECT_PROVIDERS,
                                       'catalog_provider_names':{**dict(db.execute(select(provider_workspace.CatalogProvider.key,provider_workspace.CatalogProvider.name)).all()),'printify':'Printify'},
                                       'action':order_actions.describe(db,o,request.state.permissions,u.id),
                                       'ai_faces':ai_artwork.gallery(db,o,routes,galleries),'ai_available':bool(ai_artwork.api_key()),
                                       'source_routes':routes,'galleries':galleries,'edit_lock':edit_lock,
                                       'order_sources':observed_providers(o),'drafts':drafts,'inspections':inspections,'live_dispatch_enabled':request.state.dispatch_policy.live_enabled,'artwork_signature':review_form_signature},u)

@app.post('/orders/{order_id}/items/{item_id}/provider-proposal')
def propose_provider(order_id:int, item_id:int, provider:str=Form(...), reason:str=Form(...),
                     _=Depends(guard), u:User=Depends(permit('propose_provider')), db:Session=Depends(get_db)):
    item = db.get(Item, item_id)
    if not item or item.order_id != order_id:
        raise HTTPException(404)
    if edit_lock(item, item.order):
        raise HTTPException(409, detail='This item is closed to fulfillment changes.')
    previous = item.provider or item.provider_hint
    if provider not in DIRECT_PROVIDERS or provider == previous:
        raise HTTPException(400, detail='Choose a different supported provider.')
    reason = reason.strip()
    if not reason or len(reason) > 500:
        raise HTTPException(400, detail='Enter a reason of 1 to 500 characters.')
    db.add(Activity(order_id=order_id, actor=str(u.id), event='provider_proposal',
                    detail=f'{previous or "Unassigned"} → {provider} · Item {item_id} · {reason}'))
    db.commit()
    return redirect(f'/orders/{order_id}', 'Provider change proposed for operations review.')


@app.post('/orders/{order_id}/items/{item_id}/assign')
def assign_item(order_id:int,item_id:int,request:Request,provider:str=Form(''),catalog_id:str=Form(''),product_id:str=Form(''),variant_id:str=Form(''),blueprint_id:str=Form(''),print_provider_id:str=Form(''),printarea_key:str=Form('front'),maker_location:str=Form(''),product_location:str=Form(''),design_urls:str=Form(''),csrf:str=Form(''),u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    guard(request,csrf)
    it=db.get(Item,item_id)
    if not it or it.order_id!=order_id:raise HTTPException(status_code=404)
    fields=dict(provider=provider,catalog_id=catalog_id,product_id=product_id,variant_id=variant_id,blueprint_id=blueprint_id,print_provider_id=print_provider_id,printarea_key=printarea_key,maker_location=maker_location,product_location=product_location)
    if design_urls.strip():
        return redirect(f'/orders/{order_id}','Use Upload replacement file to replace the original Teeinblue file.')
    try:
        update_item_mapping(db,item_id,fields,u.id);db.commit()
        return redirect(f'/orders/{order_id}', 'Assignment saved. Review the print file again.')
    except (WorkflowError,ValueError) as e:db.rollback();return redirect(f'/orders/{order_id}',str(e))

@app.post('/orders/{order_id}/ai-sources')
def read_ai_sources(order_id:int, draft:bool=False, _=Depends(guard), u:User=Depends(permit('design_edit'))):
    from .teeinblue import refresh_customization, TeeinblueSellerError
    try:
        photos, fields = refresh_customization(order_id)
        notice = f'Teeinblue personalization retrieved · {photos} original photos · {fields} personalization fields.'
        if not photos and not fields:
            notice += ' The API returned no photos or personalization that could be linked to this print area.'
    except TeeinblueSellerError as exc:
        if draft:
            raise HTTPException(422,str(exc)) from exc
        notice = str(exc)
    if draft:
        return {'photos':photos,'fields':fields}
    return redirect(f'/orders/{order_id}', notice)


@app.get('/tools/chat-draft-extension.zip')
def chat_extension(u:User=Depends(permit('design_edit'))):
    from io import BytesIO
    from zipfile import ZIP_DEFLATED, ZipFile
    buf = BytesIO()
    with ZipFile(buf, 'w', compression=ZIP_DEFLATED) as archive:
        for name in ('manifest.json','warmistry.js','worker.js','composer.js'):
            archive.write(root / 'chat_extension' / name, name)
    return Response(buf.getvalue(), media_type='application/zip',
                    headers={'Content-Disposition':'attachment; filename="warmistry-chat-draft.zip"'})


@app.get('/orders/{order_id}/items/{item_id}/chat-reference/{area}/{key}')
def chat_reference(order_id:int, item_id:int, area:str, key:str, version:str, framed:bool=False,
                   u:User=Depends(permit('design_edit')), db:Session=Depends(get_db)):
    from . import ai_image
    try:
        _, ctx = ai_artwork.bound_face(db,order_id,item_id,area)
        if ctx['snapshot'] != version:
            raise HTTPException(409, 'The design source has changed. Reload the order.')
        guide = bool(ctx['guide_key'] and key == ctx['guide_key'])
        url = ctx['layout'] if key == 'layout' or guide else ctx['photos'].get(key, ('',''))[1]
        if not url:
            raise HTTPException(404)
        db.rollback()  # Release the order lock before reading from its CDN.
        source = ai_image.fetch_reference(url)
        if guide:
            from .photo_expansion import guide as photo_guide
            data = photo_guide(source,ctx['region'],ctx['size'])
            if framed:
                from .photo_expansion import framed_reference
                data = framed_reference(data,ctx['size'])
        else:
            data = ai_image.reference(source)
    except ai_image.DesignError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(data, media_type='image/png', headers={'Cache-Control':'private, no-store'})


@app.post('/orders/{order_id}/items/{item_id}/photo-window')
def register_photo_window(order_id:int, item_id:int, area:str=Form(...), version:str=Form(...),
    template:UploadFile=File(...), confirm:str=Form(''), _=Depends(guard),
    u:User=Depends(permit('design_edit')), db:Session=Depends(get_db)):
    from sqlalchemy.exc import IntegrityError
    from . import ai_image
    from .models import ArtworkFile
    try:
        _, ctx = ai_artwork.bound_face(db,order_id,item_id,area)
        if ctx['snapshot'] != version or ctx['guide_key'] or ctx['size_conflict'] or confirm != 'yes':
            raise ai_image.DesignError('Reload the order and compare the mask with the photo area on this side.')
        alpha = ai_image.mask_alpha(template.file.read(ai_image.MAX_BYTES+1),ctx['size'][:2])
        db.add(ArtworkFile(object_key=ctx['mask_id'], content=ai_image.png(alpha)))
        db.add(Activity(order_id=order_id, actor=str(u.id), event='photo_window_registered',
                        detail=f'Line item {item_id} · {area}'))
        db.commit()
        notice = 'Photo area mask saved. Image generation will use this mask.'
    except IntegrityError:
        db.rollback()
        if not db.get(ArtworkFile,ctx['mask_id']):
            raise
        notice = 'Mask saved. Reload this side to check it.'
    except ai_image.DesignError as exc:
        db.rollback()
        notice = str(exc)
    return redirect(f'/orders/{order_id}',notice)


@app.post('/orders/{order_id}/items/{item_id}/chat-import')
def import_chat_artwork(order_id:int, item_id:int, area:str=Form(...), token:str=Form(...),
    version:str=Form(...), result:UploadFile=File(...), template:UploadFile|None=File(None),
    full_canvas:str=Form(''), reframe:str=Form(''), _=Depends(guard), u:User=Depends(permit('design_edit')), db:Session=Depends(get_db)):
    from . import ai_image
    from .models import AiArtwork
    import uuid
    try:
        item, ctx = ai_artwork.bound_face(db,order_id,item_id,area)
        if ctx['size_conflict']:
            raise ai_image.DesignError('The Teeinblue file dimensions differ from this print area. Check the dimensions before importing the image.')
        if version != ctx['snapshot'] or not re.fullmatch('[0-9a-f]{32}',token):
            raise ai_image.DesignError('The source has changed. Reopen this print area.')
        existing = db.scalar(select(AiArtwork).where(AiArtwork.request_key==token))
        if existing:
            if existing.item_id != item_id or existing.area != area or existing.source_hash != version:
                raise HTTPException(409)
            return redirect(f'/orders/{order_id}', 'This request has already been recorded.')
        has_mask = bool(template and template.filename)
        size = ctx['size']
        upload = result.file.read(ai_image.MAX_BYTES+1)
        if ctx['guide_key']:
            from .photo_expansion import compose
            db.rollback()
            data = compose(upload, ai_image.fetch_reference(ctx['layout']), ctx['region'], size, reframe=reframe=='yes')
            item, current = ai_artwork.bound_face(db, order_id, item_id, area)
            if current['snapshot'] != version:
                raise ai_image.DesignError('The source changed while the image was being prepared. Reopen this print area.')
            existing = db.scalar(select(AiArtwork).where(AiArtwork.request_key==token))
            if existing:
                if existing.item_id != item_id or existing.area != area or existing.source_hash != version:
                    raise HTTPException(409)
                return redirect(f'/orders/{order_id}', 'This request has already been recorded.')
            geometry = 'photo-layer'
        else:
            if has_mask == (full_canvas == 'yes'):
                raise ai_image.DesignError('Select a PNG mask or confirm that the provider uses the entire canvas.')
            alpha = ai_image.mask_alpha(template.file.read(ai_image.MAX_BYTES+1), size[:2]) if has_mask else None
            data = ai_image.print_png(upload, size, alpha)
            geometry = 'mask' if has_mask else 'canvas'
        db.add(AiArtwork(id=uuid.uuid4().hex, request_key=token, item_id=item.id, area=area, created_by=u.id,
                         source_hash=version, status='ready', width=size[0], height=size[1], dpi=size[2],
                         geometry=geometry, content=data, sha256=hashlib.sha256(data).hexdigest()))
        db.commit()
        notice = 'ChatGPT draft saved. Compare it with the Teeinblue design before selecting a file.'
    except ai_image.DesignError as exc:
        db.rollback()
        notice = str(exc)
    return redirect(f'/orders/{order_id}',notice)


@app.post('/orders/{order_id}/items/{item_id}/ai-drafts')
def generate_ai_draft(order_id:int, item_id:int, tasks:BackgroundTasks, area:str=Form(...),
    token:str=Form(...), source_hash:str=Form(...), photos:list[str]=Form([]),
    originals:list[UploadFile]=File([]), template:UploadFile|None=File(None),
    lettering:str=Form(''), no_text:str=Form(''), full_canvas:str=Form(''), consent:str=Form(''),
    _=Depends(guard), u:User=Depends(permit('design_edit')), db:Session=Depends(get_db)):
    from .ai_image import MAX_BYTES
    uploads = [f for f in originals if f.filename]
    try:
        if len(uploads) + len(photos) > 4:
            raise ai_artwork.DesignError('Select up to four original photos.')
        data = [f.file.read(MAX_BYTES+1) for f in uploads]
        mask = template.file.read(MAX_BYTES+1) if template and template.filename else None
        ai_artwork.start(db,tasks,order_id,item_id,area,token,source_hash,u.id,photos,data,
                         lettering,no_text,mask,full_canvas,consent)
        notice = 'AI design request recorded. Reload the order to see the result.'
    except ai_artwork.DesignError as exc:
        db.rollback()
        notice = str(exc)
    return redirect(f'/orders/{order_id}', notice)


@app.get('/orders/{order_id}/items/{item_id}/ai-drafts/{draft_id}')
def preview_ai_draft(order_id:int, item_id:int, draft_id:str, u:User=Depends(require_user), db:Session=Depends(get_db)):
    from .models import AiArtwork
    row = db.scalar(select(AiArtwork).join(Item).where(AiArtwork.id == draft_id, Item.id == item_id,
                    Item.order_id == order_id, AiArtwork.status == 'ready'))
    if not row:
        raise HTTPException(404)
    return Response(row.content, media_type='image/png')


@app.post('/orders/{order_id}/items/{item_id}/ai-select')
def select_ai_draft(order_id:int, item_id:int, area:str=Form(...), draft_id:str=Form(...),
    version:str=Form(...), _=Depends(guard), u:User=Depends(permit('design_edit')), db:Session=Depends(get_db)):
    try:
        ai_artwork.choose(db,order_id,item_id,area,draft_id,version,u.id)
        notice = 'AI design selected for this side. Review and approve the file before dispatch.'
    except ai_artwork.DesignError as exc:
        db.rollback()
        notice = str(exc)
    return redirect(f'/orders/{order_id}', notice)


@app.post('/orders/{order_id}/items/{item_id}/artwork-upload')
async def upload_staff_artwork(order_id:int,item_id:int,request:Request,
    artwork:UploadFile=File(...),area:str=Form('front'),csrf:str=Form(''),
    u:User=Depends(permit('design_edit')),db:Session=Depends(get_db)):
    guard(request,csrf)
    from .artwork_storage import upload_artwork,MAX_UPLOAD_BYTES,delete_artwork
    area=area.strip().lower()
    if not re.fullmatch(r'[a-z0-9_\\-]{1,40}',area):
        return redirect(f'/orders/{order_id}','Invalid print area.')
    order=db.get(Order,order_id,with_for_update=True)
    item=db.get(Item,item_id)
    if not order or not item or item.order_id!=order_id:raise HTTPException(status_code=404)
    locked=edit_lock(item,order)
    if locked:return redirect(f'/orders/{order_id}',locked)
    route=source_for(get_routes(db),item.sku)
    cards=design_cards(item,route,db.get(DirectSku,item.sku) if item.sku else None)
    if area not in {c['area'] for c in cards if c['can_upload']}:
        return redirect(f'/orders/{order_id}','The print area does not match the Teeinblue file or mapping.')
    data=await artwork.read(MAX_UPLOAD_BYTES+1)
    if len(data)>MAX_UPLOAD_BYTES:
        return redirect(f'/orders/{order_id}','The file exceeds the 12 MB upload limit.')
    try:
        info=upload_artwork(db=db,order_id=order_id,item_id=item_id,area=area,data=data)
    except ProviderError as exc:
        return redirect(f'/orders/{order_id}',str(exc)[:150])
    except Exception:
        log.exception('Artwork replacement storage failure (no file content logged)')
        return redirect(f'/orders/{order_id}','Could not save the replacement file. Try again.')
    old=db.scalar(select(ArtworkOverride).where(ArtworkOverride.item_id==item_id,ArtworkOverride.area==area))
    old_key=old.object_key if old else None
    try:
        row=old or ArtworkOverride(item_id=item_id,area=area)
        row.object_key=info['key'];row.sha256=info['sha256'];row.size_bytes=info['size']
        row.mime=info['mime'];row.filename=os.path.basename(artwork.filename or '')[:160]
        row.created_by=u.id
        db.add(row)
        record_rework(db, item)
        item.reviewed=False;item.review_signature='';item.reviewed_by=None
        db.add(Activity(order_id=order_id,actor=str(u.id),event='artwork_replaced',
                        detail=f'Staff uploaded replacement: item {item_id}, area {area}, sha256 prefix {info["sha256"][:12]}; QA reset'))
        if old_key and old_key.startswith('database/'):
            delete_artwork(old_key,db)
        db.commit()
    except Exception:
        db.rollback()
        if not info['key'].startswith('database/'):
            try:delete_artwork(info['key'],db)
            except Exception:log.warning('Artwork cleanup deferred: item=%s',item_id)
        raise
    if old_key and not old_key.startswith('database/'):
        try:delete_artwork(old_key,db)
        except Exception:log.warning('Old replacement object cleanup failed: item=%s',item_id)
    return redirect(f'/orders/{order_id}','Print file replaced. The original Teeinblue file is available. Review the replacement before dispatch.')

@app.get('/orders/{order_id}/artwork-download/{key}')
async def download_original(order_id:int,key:str,u:User=Depends(require_user),db:Session=Depends(get_db)):
    order = db.get(Order, order_id)
    if not order or not re.fullmatch('[a-f0-9]{64}', key):
        raise HTTPException(404)
    return await stream_original(find_source(order, key), order.name)


@app.get('/orders/{order_id}/items/{item_id}/artwork-preview/{area}')
def preview_staff_artwork(order_id:int,item_id:int,area:str,download:bool=False,
    u:User=Depends(require_user),db:Session=Depends(get_db)):
    item=db.get(Item,item_id)
    if not item or item.order_id!=order_id:raise HTTPException(status_code=404)
    row=db.scalar(select(ArtworkOverride).where(
        ArtworkOverride.item_id==item_id,ArtworkOverride.area==area))
    if not row:raise HTTPException(status_code=404)
    from .artwork_storage import read_artwork
    try:data=read_artwork(row.object_key,db)
    except Exception:raise HTTPException(status_code=503,detail='Private artwork preview unavailable')
    headers = {'Cache-Control':'private, no-store', 'X-Content-Type-Options':'nosniff'}
    if download:
        headers['Content-Disposition'] = attachment(f'{item.order.name}-{item.id}-{area}', '.png' if row.mime == 'image/png' else '.jpg')
    return Response(content=data, media_type=row.mime, headers=headers)

@app.api_route('/artwork-files/{file_id}',methods=['GET','HEAD'])
def deliver_artwork(file_id:str,request:Request,signature:str='',db:Session=Depends(get_db)):
    from .artwork_storage import DB_PREFIX, read_artwork, verify_delivery
    if not re.fullmatch(r'[a-f0-9]{32}\.(png|jpg)',file_id) or not verify_delivery(file_id,signature):
        raise HTTPException(status_code=404)
    key=DB_PREFIX+file_id
    row=db.scalar(select(ArtworkOverride).where(ArtworkOverride.object_key==key))
    if not row:raise HTTPException(status_code=404)
    data=b'' if request.method=='HEAD' else read_artwork(key,db)
    return Response(data,media_type=row.mime,headers={'Content-Length':str(row.size_bytes)})


@app.post('/orders/{order_id}/items/{item_id}/artwork-restore')
def restore_teeinblue_artwork(order_id:int,item_id:int,request:Request,
    area:str=Form('front'),csrf:str=Form(''),version:str=Form(''),u:User=Depends(permit('design_edit')),
    db:Session=Depends(get_db)):
    guard(request,csrf)
    order=db.get(Order,order_id,with_for_update=True)
    item=db.get(Item,item_id)
    if not order or not item or item.order_id!=order_id:raise HTTPException(status_code=404)
    locked=edit_lock(item,order)
    if locked:return redirect(f'/orders/{order_id}',locked)
    if version and version != review_form_signature(item):
        return redirect(f'/orders/{order_id}','The file has changed. Reload the order to select the Teeinblue design.')
    row=db.scalar(select(ArtworkOverride).where(ArtworkOverride.item_id==item_id,ArtworkOverride.area==area))
    if not row:return redirect(f'/orders/{order_id}','There is no replacement file for this print area.')
    from .artwork_storage import delete_artwork
    key=row.object_key
    db.delete(row)
    record_rework(db, item)
    item.reviewed=False;item.review_signature='';item.reviewed_by=None
    db.add(Activity(order_id=order_id,actor=str(u.id),event='artwork_restored',
                    detail=f'Restored original Teeinblue print area {area}; QA reset'))
    if key.startswith('database/'):
        delete_artwork(key,db)
    db.commit()
    if not key.startswith('database/'):
        try:delete_artwork(key,db)
        except Exception:log.warning('Restored artwork object cleanup failed: item=%s',item_id)
    return redirect(f'/orders/{order_id}','Original Teeinblue file restored. Review it again before dispatch.')

@app.post('/orders/{order_id}/items/{item_id}/design-check')
def check_design(order_id:int, item_id:int, request:Request, design_key:str=Form(''), confirm:str=Form(''),
                 csrf:str=Form(''), u:User=Depends(permit('design_check')), db:Session=Depends(get_db)):
    guard(request,csrf)
    order = db.get(Order,order_id,with_for_update=True)
    item = db.get(Item,item_id)
    if not order or not item or item.order_id != order_id:
        raise HTTPException(404)
    cards = design_cards(item, source_for(get_routes(db),item.sku), db.get(DirectSku,item.sku) if item.sku else None)
    state = order_detail.item_work(item, order_detail.checked_keys(db,order_id), False, cards)
    if state['locked'] or not state['files'] or design_key != state['key'] or confirm != 'yes':
        return redirect(f'/orders/{order_id}',state['locked'] or 'Check the current file and personalization before confirming.')
    if not state['checked']:
        db.add(Activity(order_id=order_id, actor=u.email, event='design_checked', detail=state['key']))
        db.commit()
    return redirect(f'/orders/{order_id}','Design check recorded.')


@app.post('/orders/{order_id}/items/{item_id}/return-for-review')
def return_for_review(order_id:int, item_id:int, reason:str=Form(...), version:str=Form(...),
                      _=Depends(guard), u:User=Depends(permit('review')), db:Session=Depends(get_db)):
    order = db.get(Order, order_id, with_for_update=True)
    item = db.get(Item, item_id)
    if not order or not item or item.order_id != order_id:
        raise HTTPException(404)
    if edit_lock(item, order) or not item.reviewed or version != review_form_signature(item):
        raise HTTPException(409, detail='This approval has changed or the item is already closed.')
    reason = reason.strip()
    if not reason or len(reason) > 500:
        raise HTTPException(400, detail='Enter a correction of 1 to 500 characters.')
    record_rework(db, item)
    item.reviewed, item.review_signature, item.reviewed_by = False, '', None
    db.add(Activity(order_id=order_id, actor=str(u.id), event='review_returned',
                    detail=f'{item_id} · {reason}'))
    db.commit()
    return redirect(f'/orders/{order_id}', 'Returned for correction. A new design check and approval are required.')


@app.post('/orders/{order_id}/items/{item_id}/review')
def approve_item(order_id:int,item_id:int,request:Request,confirm:str=Form(''),viewed_signature:str=Form(''),csrf:str=Form(''),u:User=Depends(permit('review')),db:Session=Depends(get_db)):
    guard(request,csrf)
    if confirm!='yes':return redirect(f'/orders/{order_id}','Confirm that you checked the print file.')
    order=db.get(Order,order_id,with_for_update=True)
    it=db.get(Item,item_id)
    if not order or not it or it.order_id!=order_id:raise HTTPException(status_code=404)
    if viewed_signature!=review_form_signature(it):
        return redirect(f'/orders/{order_id}','The print file or page has changed. Check the current file and approve it again.')
    report = direct_preflight(order, it.provider, db)
    mapped = any(row['item_id']==it.id and row['mapping_ok'] for row in report['items'])
    cards = design_cards(it, source_for(get_routes(db),it.sku), db.get(DirectSku,it.sku) if it.sku else None)
    state = order_detail.item_work(it, order_detail.checked_keys(db,order_id), mapped, cards)
    if state['locked'] or not state['checked'] or not mapped:
        return redirect(f'/orders/{order_id}',state['locked'] or 'Check the design and confirm the provider mapping before approval.')
    try:review_item(db,item_id,u.id);db.commit();return redirect(f'/orders/{order_id}','Print file approved.')
    except (WorkflowError,ProviderError) as e:db.rollback();return redirect(f'/orders/{order_id}',str(e))

@app.get('/orders/{order_id}/action-checks', response_class=HTMLResponse)
def action_checks(order_id:int, version:str, request:Request,
                  u:User=Depends(permit('review', 'dispatch_test', 'dispatch_live')), db:Session=Depends(get_db)):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404)
    action = order_actions.describe(db, order, request.state.permissions, u.id)
    if action['version'] != version or not (action['mode'] or action['manual_printify']):
        raise HTTPException(409, detail='Reload the order before reviewing.')
    started = datetime.now(timezone.utc)
    order_actions.inspect(db, order, action)
    order_readiness.remember(db, order, action, started)
    db.commit()
    result = render(request, 'action_checklist.html', {'order': order, 'action': action}, u)
    result.headers['Cache-Control'] = 'no-store'
    return result


@app.post('/orders/{order_id}/decision')
def order_decision(order_id:int, request:Request, version:str=Form(''), proof:str=Form(''),
                   confirm:str=Form(''), reason:str=Form(''), _=Depends(guard),
                   u:User=Depends(permit('review', 'dispatch_test', 'dispatch_live'))):
    if confirm not in ('yes', 'printify_live'):
        return redirect(f'/orders/{order_id}', 'Confirm your review before continuing.')
    try:
        message = order_actions.decide(order_id, u.id, request.session.get('sid'), version, proof, reason,
                                       printify_consent=confirm == 'printify_live')
    except (WorkflowError, ProviderError) as exc:
        message = str(exc)
    return redirect(f'/orders/{order_id}', message)


@app.post('/orders/{order_id}/release')
def release(order_id:int, request:Request, _=Depends(guard), u:User=Depends(require_user)):
    if 'dispatch_' + request.state.dispatch_policy.mode not in request.state.permissions:
        raise HTTPException(403)
    return redirect(f'/orders/{order_id}', 'Reload the order and complete the automatic checks before dispatch.')


@app.post('/orders/{order_id}/note')
def note(order_id:int,request:Request,note:str=Form(''),csrf:str=Form(''),u:User=Depends(permit('notes')),db:Session=Depends(get_db)):
    guard(request,csrf)
    o=db.get(Order,order_id)
    if not o:raise HTTPException(status_code=404)
    clean = note.strip()
    if not clean or len(clean)>2000:
        return redirect(f'/orders/{order_id}','Enter a note of 1 to 2,000 characters.')
    db.add(Activity(order_id=order_id,actor=str(u.id),event='order_note',detail=clean))
    db.commit()
    return redirect(f'/orders/{order_id}','Internal note saved.')

@app.post('/jobs/{job_id}/merchize-release')
def release_merchize_job(job_id:int, request:Request, csrf:str=Form(''),
                         u:User=Depends(permit('dispatch_live')), db:Session=Depends(get_db)):
    from .merchize import release_import
    guard(request, csrf)
    job = db.get(Job, job_id)
    if not job or job.provider != 'merchize':
        raise HTTPException(404)
    try:
        message = release_import(job_id, u.id)
    except ProviderError as exc:
        message = str(exc)
    return redirect(f'/orders/{job.order_id}', message)


@app.post('/jobs/{job_id}/reconcile')
def reconcile_job(job_id:int,request:Request,remote_id:str=Form(''),csrf:str=Form(''),u:User=Depends(permit('dispatch_test', 'dispatch_live')),db:Session=Depends(get_db)):
    guard(request,csrf)
    job=db.get(Job,job_id)
    if not job:raise HTTPException(status_code=404)
    permission = 'dispatch_test' if obj(job.submitted_snapshot, {}).get('test_order') is True else 'dispatch_live'
    if permission not in request.state.permissions:
        raise HTTPException(403)
    try:reconcile(job_id,remote_id,u.id);return redirect(f'/orders/{job.order_id}','Provider order reconciled.')
    except Exception as e:return redirect(f'/orders/{job.order_id}',str(e)[:180])

@app.get('/customers',response_class=HTMLResponse)
def customers(request:Request,q:str='',page:int=1,size:int=25,sort:str='recent',group:str='',
              processing:bool=False,complaint:bool=False,start:str='',end:str='',
              u:User=Depends(require_user),db:Session=Depends(get_db)):
    show_contacts = 'customer_contact' in request.state.permissions
    context = customer_workspace.directory(db,q,group,processing,complaint,start,end,sort,size,page,search_email=show_contacts)
    if show_contacts and context['rows']:
        log_contact_view(db, u, f'Viewed customer directory page {context["page"]}.')
    return render(request,'customers.html',context,u)


@app.get('/customers/export.csv')
def customer_export(request:Request, u:User=Depends(permit('customer_export')), db:Session=Depends(get_db)):
    contacts = 'customer_contact' in request.state.permissions
    response = export_customers_csv(db, contacts)
    db.add(Activity(actor=str(u.id), event='customer_export',
                    detail='Exported customer directory with contact details.' if contacts
                           else 'Exported customer directory without contact details.'))
    db.commit()
    return response


@app.get('/customers/{customer_id}',response_class=HTMLResponse)
def customer_profile(customer_id:int,request:Request,u:User=Depends(require_user),db:Session=Depends(get_db)):
    customer = db.get(Customer, customer_id)
    if not customer:
        raise HTTPException(404)
    if 'customer_contact' in request.state.permissions:
        log_contact_view(db, u, f'Viewed contact details for customer #{customer.id}.')
    return render(request, 'customer_profile.html', customer_workspace.profile(db,customer), u)


@app.post('/customers/{customer_id}/entries')
def customer_entry(customer_id:int,request:Request,kind:str=Form(...),body:str=Form(...),
                   order_id:int|None=Form(None),resolves_id:int|None=Form(None),request_id:str=Form(...),
                   csrf:str=Form(''),u:User=Depends(permit('notes')),db:Session=Depends(get_db)):
    guard(request,csrf)
    customer_workspace.save_entry(db,customer_id,u,kind,body,order_id,resolves_id,request_id)
    return redirect(f'/customers/{customer_id}','Saved to the customer profile.')


from . import printify_catalog
from . import catalog_gallery
performance_routes.install(app, permit, guard, render, redirect, get_db)
catalog_gallery.install(app, permit, render, get_db)
provider_workspace.install(app, permit, guard, render, redirect, get_db)
printify_catalog.install(app, permit, guard, render, redirect, get_db)


@app.get('/mappings',response_class=HTMLResponse)
def mappings(request:Request,view:str='providers',q:str='',provider:str='',status:str='',u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    m=db.scalars(select(Mapping).order_by(Mapping.sku)).all()
    candidate=db.get(State,'teeinblue_round_ceramic_crosswalk')
    from .ingestion import obj
    evidence=obj(candidate.value,{}) if candidate else {}
    if not isinstance(evidence,dict):evidence={}
    direct=db.scalars(select(DirectSku).order_by(DirectSku.shopify_sku)).all()
    report=db.get(State,REPORT)
    cards = provider_workspace.directory_cards(db, direct)
    names = {c['key']:c['name'] for c in cards}
    text = q.strip().casefold()
    visible = [d for d in direct if (not provider or d.provider == provider)
               and (not status or status == ('approved' if d.confirmed else 'draft'))
               and any(text in (v or '').casefold() for v in (d.shopify_sku, d.provider_variant_id,
                       d.fulfilled_sku, d.fulfillment_catalog_id, names.get(d.provider, d.provider)))]
    return render(request,'mappings.html',{'source_report':obj(report.value) if report else {},
        'mappings':m,'crosswalk_evidence':evidence,'direct_mappings':visible,'total':len(direct),
        'approved':sum(d.confirmed for d in direct), 'cards':cards, 'names':names, 'view':view,
        'q':q, 'provider':provider, 'status':status},u)

@app.post('/mappings/teeinblue-sources')
def import_source_catalog(request:Request,catalog:UploadFile=File(...),csrf:str=Form(''),
                          u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    guard(request,csrf)
    raw=catalog.file.read(2_000_001)
    if len(raw)>2_000_000:
        raise HTTPException(400,detail='The catalog exceeds the 2 MB limit.')
    try:
        routes=directory(json.loads(raw), registered=catalog_names(db))
    except (ValueError,KeyError,IndexError,TypeError,AttributeError) as exc:
        raise HTTPException(400,detail='Invalid Product Base catalog.') from exc
    store_directory(db,routes)
    db.commit()
    report=reconcile_orders(db,u)
    db.commit()
    return redirect('/mappings?view=tools',f"Reconciled the source provider for {report['lines']} line items across {report['orders']} orders.")


@app.get('/mappings/export.csv')
def export_mappings(u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    import csv
    from io import StringIO
    output=StringIO(newline='')
    writer=csv.writer(output)
    writer.writerow(['Shopify SKU','Teeinblue Product Base','TIB Variant','Provider',
                     'Provider Product','Provider Variant ID','Fulfilled SKU','Print Areas',
                     'Made In Location','Product Location','Status','Review note'])
    direct={r.shopify_sku:r for r in db.scalars(select(DirectSku))}
    skus=set(db.scalars(select(Item.sku).distinct().where(Item.sku!=''))) | set(direct)
    for sku in sorted(skus):
        row=direct.get(sku)
        if row is None:
            route=source_for(get_routes(db),sku) or {}
            parsed=parse_shopify_campaign_sku(sku) or {}
            fields=[sku,route.get('base',''),parsed.get('tib_variant_id','') if route else '',route.get('provider',''),
                    route.get('catalog','')]+['']*5+['NEEDS REVIEW','No direct mapping exists for this order SKU.']
        else:
            fields=[sku,row.teeinblue_product_base_id,row.teeinblue_variant_id,row.provider,
                    row.fulfillment_catalog_id,row.provider_variant_id,row.fulfilled_sku,
                    ', '.join(obj(row.printarea_keys_json,[])),row.maker_location,row.product_location,
                    'VERIFIED' if row.confirmed else 'NEEDS REVIEW',
                    'Approved.' if row.confirmed else 'Draft awaiting verification and approval.']
        writer.writerow(["'"+v if v and v.lstrip().startswith(('=','+','-','@')) else v for v in fields])
    return Response('\ufeff'+output.getvalue(),media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':'attachment; filename="warmistry-product-mapping.csv"',
                             'Cache-Control':'private, no-store'})

@app.get('/mappings/assistant',response_class=HTMLResponse)
def guided_product_mapping(request:Request,base_id:str='',provider:str='printway',
    query:str='',code:str='',sku:str='',tib_variant_id:str='',source_sku:str='',u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    """Guided lookup. Supplier responses are candidates, never approved mappings."""
    from .assisted_mapping import source_product,candidate_products,MatchingError
    from .provider_catalog_browser import CatalogError
    source=None; candidates=[];error=''
    if provider not in ('printway','dreamship'):provider='printway'
    from .source_routing import get_routes, source_for
    from .teeinblue_crosswalk import parse_shopify_campaign_sku
    choices = []
    if code and not base_id:
        routes = get_routes(db)
        for store_sku in db.scalars(select(Item.sku).where(Item.remaining>0, Item.sku!='').distinct().order_by(Item.sku)):
            route = source_for(routes, store_sku)
            if route and not route.get('changed') and route['provider']==provider and route['catalog']==code:
                choices.append((store_sku,route['name'],route['base']))
    if source_sku:
        route = source_for(get_routes(db), source_sku)
        if route and not route.get('changed') and route['provider']==provider and route['catalog']==code:
            base_id, sku = route['base'], source_sku
            tib_variant_id = parse_shopify_campaign_sku(sku)['tib_variant_id']
        else:
            error = 'The selected SKU does not match this supplier product.'
            base_id = ''
    if base_id:
        try:
            source=source_product(base_id)
            term=(query or source.get('name') or '').strip()
            # When Teeinblue explicitly supplies catalog code, query its details.
            # This remains only a proposal; never infer product equivalence.
            lookup_code=code or (source.get('catalog_code','') if provider=='printway' else '')
            candidates=candidate_products(provider,search=term,code=lookup_code)
        except (MatchingError,CatalogError) as exc:
            error=str(exc)[:220]
    selected_route = source_for(get_routes(db), sku) if sku else None
    return render(request,'mapping_assistant.html',{
        'selected_fulfilled':selected_route['fulfilled'] if selected_route and selected_route['provider']==provider else '',
        'source':source,'candidates':candidates,'choices':choices,'error':error,
        'base_id':base_id,'provider':provider,'query':query,'code':code,
        'sku':sku,'tib_variant_id':tib_variant_id},u)

@app.post('/mappings/assistant/approve')
def guided_mapping_approve(request:Request,sku:str=Form(''),
    source_verified:str=Form(''),product_verified:str=Form(''),
    variant_verified:str=Form(''),areas_verified:str=Form(''),
    csrf:str=Form(''),u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    """Explicit staff approval of supplier evidence. Never creates provider orders."""
    guard(request,csrf)
    sku=sku.strip()
    if any(flag!='yes' for flag in (source_verified,product_verified,variant_verified,areas_verified)):
        return redirect('/mappings','An authorized mapping operator must verify the sources, material, size, variant, and print areas.')
    row=db.get(DirectSku,sku,with_for_update=True)
    if not row or row.confirmed or row.provider not in ('printway','dreamship'):
        return redirect('/mappings','The draft mapping is missing, already approved, or assigned to a different provider.')
    from .assisted_mapping import source_product,printway_detail,MatchingError
    from .provider_catalog_browser import browse,CatalogError
    try:
        source=source_product(row.teeinblue_product_base_id)
        if source['status']=='verified' and not any(
            v['id']==row.teeinblue_variant_id for v in source['variants']):
            raise MatchingError('The Teeinblue variant no longer belongs to this Product Base.')
        if row.provider=='printway':
            vendor=printway_detail(row.fulfillment_catalog_id)
        else:
            result=browse('dreamship',item_id=row.fulfillment_catalog_id)
            if len(result['items'])!=1 or result['items'][0]['id']!=row.fulfillment_catalog_id:
                raise MatchingError('The Dreamship Item ID does not match the mapping.')
            vendor=result['items'][0]
        variant=next((v for v in vendor['variants'] if v['id']==row.provider_variant_id and v['id']),None)
        if not variant:raise MatchingError('The provider no longer lists the selected variant.')
        expected=json.loads(row.printarea_keys_json or '[]')
        if not isinstance(expected,list) or not expected:
            raise MatchingError('The mapping is missing print areas.')
        available={a['key'] for a in vendor['print_areas'] if a['key']}
        if not available or not set(expected).issubset(available):
            raise MatchingError('The provider catalog does not verify these print areas.')
        if row.provider=='printway':
            if not all((row.fulfilled_sku,row.maker_location)):
                raise MatchingError('The Printway Fulfilled SKU or production location is missing.')
            if variant['sku']!=row.fulfilled_sku:
                raise MatchingError('Could not verify the Printway variant SKU.')
    except (MatchingError,CatalogError,ValueError,TypeError) as exc:
        return redirect('/mappings','Approval blocked: '+str(exc)[:180])
    fields={
        'provider':row.provider,
        'catalog_id':row.fulfillment_catalog_id,
        'product_id':row.teeinblue_product_base_id,
        'variant_id':row.provider_variant_id,
        'printarea_key':expected[0],
        'maker_location':row.maker_location,
        'product_location':row.product_location,
    }
    existing=db.get(Mapping,sku,with_for_update=True)
    if existing and any(getattr(existing,key)!=value for key,value in fields.items()):
        return redirect('/mappings','This SKU already has a different mapping. Reconcile it before making changes.')
    if not existing:
        db.add(Mapping(sku=sku,**fields))
    row.confirmed=True;row.confirmed_by=u.id
    db.add(Activity(actor=str(u.id), event='mapping_approved', detail=f'SKU {sku}'))
    db.commit()
    return redirect('/mappings','Mapping approved after API verification. No production order was sent.')

@app.post('/mappings/assistant/draft')
def guided_mapping_draft(request:Request,
    base_id:str=Form(''),provider:str=Form(''),sku:str=Form(''),
    tib_variant_id:str=Form(''),provider_product:str=Form(''),
    provider_variant_id:str=Form(''),fulfilled_sku:str=Form(''),
    printarea_keys:str=Form(''),maker_location:str=Form(''),
    product_location:str=Form(''),csrf:str=Form(''),
    u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    """Save an UNAPPROVED candidate only after server-side supplier readback."""
    guard(request,csrf)
    from .assisted_mapping import printway_detail,MatchingError,source_product
    from .provider_catalog_browser import browse,CatalogError
    if provider not in ('printway','dreamship'):
        return redirect('/mappings/assistant','Only Printway and Dreamship are supported.')
    if not re.fullmatch(r'[1-9][0-9]{0,10}',base_id):
        return redirect('/mappings/assistant','Invalid Teeinblue Product Base ID.')
    sku=sku.strip();tib_variant_id=tib_variant_id.strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{4,250}',sku) or not re.fullmatch(r'[1-9][0-9]{0,17}',tib_variant_id):
        return redirect('/mappings/assistant','Invalid SKU or Teeinblue Variant ID.')
    parsed=parse_shopify_campaign_sku(sku)
    if parsed and parsed['tib_variant_id']!=tib_variant_id:
        return redirect('/mappings/assistant','The SKU does not match the Teeinblue Variant ID.')
    source=source_product(base_id)
    if source['status']=='verified' and not any(v['id']==tib_variant_id for v in source['variants']):
        return redirect('/mappings/assistant','This Product Base does not contain the Teeinblue Variant ID.')
    try:
        if provider=='printway':
            product=printway_detail(provider_product)
        else:
            if not re.fullmatch(r'[1-9][0-9]{0,17}',provider_product):
                raise MatchingError('Invalid Dreamship Item ID.')
            result=browse('dreamship',item_id=provider_product)
            if len(result['items'])!=1 or result['items'][0]['id']!=provider_product:
                raise MatchingError('Could not verify the Dreamship Item ID.')
            product=result['items'][0]
        variants=product['variants']
        selected=next((v for v in variants if v['id']==provider_variant_id and v['id']),None)
        if not selected:
            raise MatchingError('The product detail API has not verified the Variant ID.')
        areas=[a.strip().lower() for a in printarea_keys.split(',') if a.strip()]
        if (not areas or len(areas)>10 or len(areas)!=len(set(areas))
            or any(not re.fullmatch(r'[a-z0-9_-]{1,40}',a) for a in areas)):
            raise MatchingError('Invalid print area.')
        supplier_areas={a['key'] for a in product['print_areas'] if a['key']}
        if supplier_areas and not set(areas).issubset(supplier_areas):
            raise MatchingError('The print area differs from the provider catalog.')
        # Printway item_sku is supplier-side evidence, not Teeinblue's sku.
        if provider=='printway' and selected['sku'] and fulfilled_sku.strip()!=selected['sku']:
            raise MatchingError('The Fulfilled SKU must match the variant SKU returned by Printway.')
        if provider=='printway' and (not fulfilled_sku.strip()
             or not maker_location.strip()):
            raise MatchingError('Printway requires a verified Fulfilled SKU, Made In Location, and Product Location.')
    except (MatchingError,CatalogError) as exc:
        return redirect('/mappings/assistant',str(exc)[:200])
    existing=db.get(DirectSku,sku,with_for_update=True)
    if existing and existing.confirmed:
        return redirect('/mappings','The assistant cannot overwrite an approved mapping.')
    if existing and existing.provider not in ('',provider):
        return redirect('/mappings','This SKU has a draft mapping for another provider. Reconcile it first.')
    row=existing or DirectSku(shopify_sku=sku)
    db.add(row)
    row.provider=provider
    row.teeinblue_product_base_id=base_id
    row.teeinblue_variant_id=tib_variant_id
    row.fulfillment_catalog_id=provider_product
    row.provider_variant_id=provider_variant_id
    row.fulfilled_sku=fulfilled_sku.strip()[:250] if provider=='printway' else ''
    row.printarea_keys_json=json.dumps(areas)
    row.maker_location=maker_location.strip()[:80] if provider=='printway' else ''
    row.product_location=product_location.strip()[:80] if provider=='printway' else ''
    row.confirmed=False;row.confirmed_by=None
    db.add(Activity(actor=str(u.id), event='mapping_draft', detail=f'SKU {sku}'))
    db.commit()
    return redirect('/mappings','Draft mapping saved from the provider API. An authorized mapping operator must verify the material, size, and print areas and approve the mapping before dispatch.')

@app.get('/mappings/catalog/{provider}',response_class=HTMLResponse)
def supplier_catalog_page(provider:str,request:Request,page:int=1,item_id:str='',
    u:User=Depends(permit('mapping'))):
    from .provider_catalog_browser import browse,CatalogError
    if not item_id and provider in ("dreamship","printway"):
        return redirect("/mappings/gallery/"+provider+"?page="+str(page))
    try:
        result=browse(provider,page=page,item_id=item_id)
        error=''
    except CatalogError as exc:
        result={'provider':provider,'page':page,'items':[],'total_page':None}
        error=str(exc)[:200]
    return render(request,'supplier_catalog.html',{'catalog':result,'error':error,
        'item_id':item_id},u)

@app.post('/mappings')
def save_mapping(request:Request,sku:str=Form(...),provider:str=Form(...),catalog_id:str=Form(''),product_id:str=Form(''),variant_id:str=Form(''),blueprint_id:str=Form(''),print_provider_id:str=Form(''),printarea_key:str=Form('front'),maker_location:str=Form(''),product_location:str=Form(''),csrf:str=Form(''),u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    guard(request,csrf)
    if provider == 'printify':return redirect('/mappings/printify/catalog')
    if provider not in ('printway','dreamship'):raise HTTPException(400,detail='Unknown provider catalog')
    sku=sku.strip()[:250]
    if not sku:raise HTTPException(400,detail='SKU is required')
    direct = db.get(DirectSku, sku, with_for_update=True)
    if direct and direct.confirmed:
        return redirect('/mappings','This SKU already has an approved mapping. Reconcile it before making changes.')
    m=db.get(Mapping,sku,with_for_update=True)
    if not m:m=Mapping(sku=sku);db.add(m)
    for key,val in dict(provider=provider,catalog_id=catalog_id,product_id=product_id,variant_id=variant_id,blueprint_id=blueprint_id,print_provider_id=print_provider_id,printarea_key=printarea_key,maker_location=maker_location,product_location=product_location).items():setattr(m,key,val[:250])
    db.add(Activity(actor=str(u.id), event='sku_mapping', detail=f'SKU {sku}'))
    db.commit()
    return redirect('/mappings','SKU saved for new orders. Confirm existing orders individually.')

@app.post('/mappings/direct-merchize')
def save_direct_merchize(request:Request, source:str=Form(...), verified:str=Form(''),
                         csrf:str=Form(''), u:User=Depends(permit('mapping')), db:Session=Depends(get_db)):
    from .merchize_mapping import save_base
    guard(request, csrf)
    if verified != 'yes' or len(source) > 60000:
        return redirect('/mappings', 'Verify the source, Shopify SKUs, sizes and print areas first.')
    try:
        count = save_base(db, u, json.loads(source))
        db.commit()
    except (TypeError, ValueError, AttributeError, KeyError, IndexError, ProviderError) as exc:
        db.rollback()
        return redirect('/mappings', 'Merchize mapping blocked: ' + str(exc)[:180])
    return redirect('/mappings', f'Approved {count} Merchize SKU mappings.')


@app.post('/mappings/direct-dreamship')
def save_direct_dreamship(request:Request,sku:str=Form(''),teeinblue_product_base_id:str=Form(''),
    teeinblue_variant_id:str=Form(''),dreamship_item_id:str=Form(''),
    provider_variant_id:str=Form(''),printarea_keys:str=Form('front'),
    confirm_mapping:str=Form(''),supplier_verified:str=Form(''),csrf:str=Form(''),
    u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    guard(request,csrf)
    sku=sku.strip()
    if not re.fullmatch(r'[A-Za-z0-9_\\-]{4,250}',sku):
        return redirect('/mappings','Invalid Shopify SKU.')
    if any(not re.fullmatch(r'[1-9][0-9]{0,17}',v.strip()) for v in
           (teeinblue_product_base_id,teeinblue_variant_id,dreamship_item_id,provider_variant_id)):
        return redirect('/mappings','Enter numeric IDs for the Teeinblue Product Base, Teeinblue Variant, Dreamship Item, and Dreamship Item Variant.')
    parsed=parse_shopify_campaign_sku(sku)
    if parsed and parsed['tib_variant_id'] != teeinblue_variant_id:
        return redirect('/mappings','The Shopify SKU does not match the Teeinblue Variant ID.')
    areas=[x.strip().lower() for x in printarea_keys.split(',') if x.strip()]
    if not areas or len(areas)>10 or len(set(areas))!=len(areas) or any(
        not re.fullmatch(r'[a-z0-9_\\-]{1,40}',a) for a in areas):
        return redirect('/mappings','Invalid Dreamship print area keys.')
    approved=confirm_mapping=='yes' and supplier_verified=='yes'
    row=db.get(DirectSku,sku,with_for_update=True)
    if row and row.confirmed:
        return redirect('/mappings','This mapping has been approved and cannot be overwritten here.')
    if not row:row=DirectSku(shopify_sku=sku);db.add(row)
    row.provider='dreamship';row.teeinblue_product_base_id=teeinblue_product_base_id.strip()
    row.teeinblue_variant_id=teeinblue_variant_id.strip()
    row.fulfillment_catalog_id=dreamship_item_id.strip()
    row.provider_variant_id=provider_variant_id.strip()
    row.fulfilled_sku='';row.maker_location='';row.product_location=''
    row.printarea_keys_json=json.dumps(areas)
    row.confirmed=approved;row.confirmed_by=u.id if approved else None
    if approved:
        existing=db.get(Mapping,sku,with_for_update=True)
        if existing and existing.provider not in ('','dreamship'):
            db.rollback()
            return redirect('/mappings','This SKU is already assigned to another provider and cannot be overwritten.')
        if not existing:existing=Mapping(sku=sku);db.add(existing)
        existing.provider='dreamship'
        existing.variant_id=provider_variant_id.strip()
        existing.product_id=teeinblue_product_base_id.strip()
        existing.catalog_id=dreamship_item_id.strip()
        existing.printarea_key=areas[0]
    db.add(Activity(actor=str(u.id), event='mapping_approved' if approved else 'mapping_draft', detail=f'SKU {sku}'))
    db.commit()
    return redirect('/mappings','Dreamship mapping approved. No order was sent.' if approved else 'Dreamship mapping saved as a draft.')

@app.post('/mappings/direct-printway')
def save_direct_printway(request:Request,sku:str=Form(''),teeinblue_product_base_id:str=Form(''),
    teeinblue_variant_id:str=Form(''),fulfilled_sku:str=Form(''),fulfillment_catalog_id:str=Form(''),
    provider_variant_id:str=Form(''),printarea_keys:str=Form('front,back'),maker_location:str=Form(''),
    product_location:str=Form(''),confirm_mapping:str=Form(''),supplier_verified:str=Form(''),
    csrf:str=Form(''),u:User=Depends(permit('mapping')),db:Session=Depends(get_db)):
    guard(request,csrf)
    sku=sku.strip()
    if not re.fullmatch(r'[A-Za-z0-9_\-]{4,250}',sku):
        return redirect('/mappings','Invalid Shopify SKU')
    if not (re.fullmatch(r'\d+',teeinblue_product_base_id or '') and
            re.fullmatch(r'\d+',teeinblue_variant_id or '')):
        return redirect('/mappings','Enter a valid Teeinblue Product Base ID and Variant ID')
    parsed=parse_shopify_campaign_sku(sku)
    if parsed and parsed['tib_variant_id']!=teeinblue_variant_id:
        return redirect('/mappings','The Shopify SKU does not match the Teeinblue Variant ID')
    areas=[x.strip().lower() for x in printarea_keys.split(',') if x.strip()]
    if not areas or len(areas)>10 or len(set(areas))!=len(areas) or any(
       not re.fullmatch(r'[a-z0-9_\-]{1,50}',a) for a in areas):
        return redirect('/mappings','Enter a valid list of print areas, such as front,back')
    if any(len(v)>150 for v in (fulfilled_sku,fulfillment_catalog_id,provider_variant_id,
                                  maker_location,product_location)):
        return redirect('/mappings','The input is too long')
    approval=confirm_mapping=='yes' and supplier_verified=='yes'
    if approval and not all(x.strip() for x in
         (fulfilled_sku,fulfillment_catalog_id,provider_variant_id,maker_location)):
        return redirect('/mappings','The Printway product identifiers and production location are required for approval')
    row=db.get(DirectSku,sku,with_for_update=True)
    if not row:
        row=DirectSku(shopify_sku=sku);db.add(row)
    if row.confirmed:
        return redirect('/mappings','Reconcile this approved mapping before changing it')
    row.provider='printway'
    row.teeinblue_product_base_id=teeinblue_product_base_id.strip()
    row.teeinblue_variant_id=teeinblue_variant_id.strip()
    row.fulfilled_sku=fulfilled_sku.strip()
    row.fulfillment_catalog_id=fulfillment_catalog_id.strip()
    row.provider_variant_id=provider_variant_id.strip()
    row.printarea_keys_json=json.dumps(areas)
    row.maker_location=maker_location.strip()
    row.product_location=product_location.strip()
    row.confirmed=approval
    row.confirmed_by=u.id if approval else None
    if approval:
        # Only after explicit human vendor-data verification do we seed the
        # existing mapping used for future order import. No orders are dispatched.
        existing=db.get(Mapping,sku,with_for_update=True)
        if existing and existing.provider not in ('','printway'):
            db.rollback()
            return redirect('/mappings','This SKU is already assigned to another provider and cannot be overwritten')
        if not existing:
            existing=Mapping(sku=sku);db.add(existing)
        existing.provider='printway'
        existing.variant_id=provider_variant_id.strip()
        existing.product_id=teeinblue_product_base_id.strip()
        existing.catalog_id=fulfillment_catalog_id.strip()
        existing.printarea_key=areas[0]
        existing.maker_location=maker_location.strip()
        existing.product_location=product_location.strip()
    db.add(Activity(actor=str(u.id), event='mapping_approved' if approval else 'mapping_draft', detail=f'SKU {sku}'))
    db.commit()
    return redirect('/mappings','Direct Printway mapping approved' if approval else 'Draft mapping saved. It has not been applied to orders.')


@app.get('/orders/{order_id}/preflight/{provider}')
def check_direct_order(order_id:int,provider:str,u:User=Depends(permit('review', 'design_check', 'mapping', 'dispatch_test', 'dispatch_live')),db:Session=Depends(get_db)):
    order=db.get(Order,order_id)
    if not order:raise HTTPException(status_code=404)
    report=direct_preflight(order,provider,db,actor_id=u.id)
    # No customer contact, shipping address, artwork URL or API tokens returned.
    return JSONResponse(report,headers={'Cache-Control':'no-store'})


@app.get('/integrations',response_class=HTMLResponse)
def integrations(request:Request,section:str='sources',u:User=Depends(permit('api_admin')),db:Session=Depends(get_db)):
    from .ingestion import obj
    record=db.get(State,'teeinblue_last_sync')
    last=obj(record.value,{}) if record else {}
    if not isinstance(last,dict):last={}
    mcp_record=db.get(State,'teeinblue_mcp_last_check')
    mcp_last=obj(mcp_record.value,{}) if mcp_record else {}
    if not isinstance(mcp_last,dict):mcp_last={}
    tracking_poll=db.get(State,'supplier_tracking_last_poll')
    web_poll=db.get(State,'supplier_tracking_web_poll')
    states={'tracking_web':obj(web_poll.value,{}) if web_poll else {},
            'tracking_poll':obj(tracking_poll.value,{}) if tracking_poll else {},'airtable':bool(settings.airtable_token and settings.airtable_base_id), 'order_source':settings.order_source,'shopify':bool(settings.shop_domain and (settings.shopify_admin_api_access_token or (settings.shopify_client_id and settings.shopify_client_secret))),
            'teeinblue':last.get('status')=='ok' or bool(settings.teeinblue_api_key),
            'teeinblue_web':bool(settings.teeinblue_api_key and settings.teeinblue_order_url_template),
            'teeinblue_last':last,'teeinblue_mcp_last':mcp_last,
            'printify':bool(settings.printify_token and settings.printify_shop_id),
            'printway':bool(settings.printway_token and os.getenv('PRINTWAY_CREATE_PATH','/order/create-new-order')),
            'dreamship':bool(settings.dreamship_token),
            'merchize':bool(settings.merchize_base and settings.merchize_token),
            'direct_live':request.state.dispatch_policy.live_enabled,
            'printify_setup':printify_catalog.dispatch_setup()}
    if section not in ('sources','providers','tracking','dispatch'):
        section = 'sources'
    if section == 'dispatch' and 'mode_admin' not in request.state.permissions:
        raise HTTPException(403)
    airtable_last = None
    if section == 'sources':
        mark = db.get(State,'airtable_last_success')
        if mark:
            try:
                airtable_last = customer_workspace.when(datetime.fromtimestamp(float(mark.value),timezone.utc))
            except (ValueError, OverflowError, TypeError, OSError):
                pass
    return render(request,'integrations.html',{'states':states,'section':section,'airtable_last':airtable_last},u)


@app.post('/integrations/check-catalog/{provider}')
def check_provider_catalog(provider:str, request:Request, csrf:str=Form(''), u:User=Depends(permit('api_admin'))):
    from .provider_catalog_browser import browse, CatalogError
    guard(request,csrf)
    if provider not in ('dreamship','printway'):
        raise HTTPException(404)
    name = provider_workspace.NATIVE[provider]
    try:
        result = browse(provider,limit=1)
        if any(row.get('id') or row.get('code') for row in result['items']):
            message = f'{name} connection verified. The product catalog is readable.'
        else:
            message = f'{name} responded, but the catalog check returned no identifiable products.'
    except CatalogError as exc:
        message = f'{name} catalog check failed. {exc}'
    return redirect('/integrations?section=providers',message)

@app.post('/integrations/check-merchize')
def check_merchize_connection(request:Request, csrf:str=Form(''), u:User=Depends(permit('api_admin'))):
    from .merchize import Merchize
    guard(request, csrf)
    api = Merchize()
    try:
        catalog = api.read('GET', '/product/catalog', params={'limit': 1, 'page': 1})
        if not isinstance(catalog, dict) or not isinstance(catalog.get('products'), list):
            raise ProviderError('Merchize catalog response was incomplete.')
        api.check_unused('#WARMISTRY-CHECK-' + secrets.token_hex(6))
    except ProviderError as exc:
        return redirect('/integrations?section=providers', 'Merchize connection check failed: ' + str(exc))
    return redirect('/integrations?section=providers', 'Merchize catalog and external order lookup verified.')


@app.post('/integrations/check-shopify')
def check_shopify_connection(request:Request,csrf:str=Form(''),u:User=Depends(permit('api_admin'))):
    """Read-only preflight: validate store identity and read scopes without importing orders."""
    guard(request,csrf)
    if settings.order_source != 'shopify':
        return redirect('/integrations','Direct Shopify access is disabled for this order source.')
    s=Shopify()
    try:
        store=(s.graph('query { shop { name myshopifyDomain } }').get('shop') or {})
        if str(store.get('myshopifyDomain') or '').lower()!=settings.shop_domain.lower():
            raise ShopifyError('Shopify returned a store that differs from the configured domain.')
        s.graph('query { orders(first:1,query:"status:any") { nodes { id } } }')
        s.graph('query { customers(first:1) { nodes { id } } }')
        return redirect('/integrations','Verified the Shopify connection and read access to orders and customers. No orders were imported.')
    except Exception as e:
        log.warning('Shopify read-only preflight failed: %s',type(e).__name__)
        message=str(e)[:180] if isinstance(e,ShopifyError) else 'Could not verify the connection. Check the Render logs.'
        return redirect('/integrations','Shopify connection check failed: '+message)
    finally:
        s.http.close()

@app.post('/integrations/check-airtable')
def check_airtable_connection(request:Request,csrf:str=Form(''),u:User=Depends(permit('api_admin'))):
    guard(request,csrf)
    try:
        info=describe()
        if not info['configured']:return redirect('/integrations','The Airtable Base ID or personal access token is missing.')
        issues=info.get('issues') or []
        if issues:return redirect('/integrations','Airtable schema retrieved. Check these fields: '+', '.join(issues)[:130])
        return redirect('/integrations','Verified the Airtable schema and the Orders and Order items tables. No records were imported.')
    except Exception as e:
        log.warning('Airtable schema check failed: %s',type(e).__name__)
        return redirect('/integrations','Airtable check failed: '+str(e)[:150])

@app.get('/integrations/airtable-schema')
def airtable_schema(u:User=Depends(permit('api_admin'))):
    try:return JSONResponse(describe(),headers={'Cache-Control':'no-store'})
    except Exception as e:
        return JSONResponse({'error':str(e)[:150]},status_code=400,headers={'Cache-Control':'no-store'})

@app.post('/integrations/sync')
def sync_now(request:Request,csrf:str=Form(''),u:User=Depends(permit('api_admin'))):
    guard(request,csrf)
    if settings.order_source == 'airtable':
        try:
            result=sync_airtable(max_pages=100,force=True)
            return redirect('/integrations',f"Airtable imported or updated {result.get('orders',0)} orders and skipped {result.get('skipped',0)} orders without items.")
        except Exception as e:
            log.warning('Airtable sync failed: %s',type(e).__name__)
            return redirect('/integrations','Airtable sync failed: '+str(e)[:150])
    try:n=sync_orders(max_pages=4);return redirect('/integrations',f'Imported or updated {n} orders in this batch.')
    except Exception as e:
        log.warning('Shopify sync failed: %s',type(e).__name__)
        return redirect('/integrations',f'Sync failed: {str(e)[:200]}')

@app.get('/activity',response_class=HTMLResponse)
def activity(request:Request,u:User=Depends(permit('activity')),db:Session=Depends(get_db)):
    rows=db.scalars(select(Activity).order_by(Activity.created_at.desc()).limit(200)).all()
    return render(request,'activity.html',{'activity':rows},u)

team_routes.install(app, require_admin, get_db, guard, render, redirect, ph)
dispatch_policy.install(app, require_admin, get_db, guard, redirect)


# Public webhooks: auth is HMAC over raw body, not cookie or CSRF.
@app.post('/webhooks/shopify')
async def shopify_webhook(request:Request):
    if settings.order_source == 'airtable':
        return {'ok':True,'ignored':True,'reason':'Airtable is the selected import source'}
    if not settings.shopify_webhook_secret:raise HTTPException(503,detail='Webhook not configured')
    body=await request.body()
    if len(body)>4_000_000:raise HTTPException(413)
    mac=base64.b64encode(hmac.new(settings.shopify_webhook_secret.encode(),body,hashlib.sha256).digest()).decode()
    if not hmac.compare_digest(mac,request.headers.get('X-Shopify-Hmac-Sha256','')):raise HTTPException(401)
    shop=request.headers.get('X-Shopify-Shop-Domain','')
    if shop!=settings.shop_domain:raise HTTPException(403)
    topic=request.headers.get('X-Shopify-Topic','')
    if topic not in {'orders/create','orders/updated','orders/cancelled'}:return {'ok':True,'ignored':True}
    data=json.loads(body)
    try:
        # Normalize REST webhook numeric IDs to GraphQL global IDs.
        data['id']='gid://shopify/Order/'+str(data['id'])
        for line in data.get('line_items',[]):line['id']='gid://shopify/LineItem/'+str(line['id'])
        customer=data.get('customer')
        if isinstance(customer,dict) and customer.get('id') is not None:
            customer['id']='gid://shopify/Customer/'+str(customer['id'])
        key=request.headers.get('X-Shopify-Webhook-Id') or hashlib.sha256(body).hexdigest()
        with SessionLocal.begin() as db:
            if db.scalar(select(Event).where(Event.key==key)):return {'ok':True,'duplicate':True}
            row=record_order(db,data)
            db.add(Event(key=key,source='shopify'))
            db.add(Activity(order_id=row.id,actor='shopify',event='webhook',detail=topic))
    except Exception as e:
        log.exception('Shopify webhook handler error')
        raise HTTPException(500,detail='Webhook not processed; retry') from e
    return {'ok':True}

@app.post('/webhooks/dreamship')
async def dreamship_webhook(request:Request):
    secret=settings.dreamship_webhook_secret or settings.dreamship_token
    if not secret:raise HTTPException(503)
    body=await request.body()
    if len(body)>2_000_000:raise HTTPException(413)
    candidate=hmac.new(secret.encode(),body,hashlib.sha256).hexdigest()
    header=request.headers.get('X-Dreamship-Signature','')
    if not any(hmac.compare_digest(candidate,part.strip().removeprefix('sha256=')) for part in header.split(',')):raise HTTPException(401)
    data=json.loads(body)
    remote=str(data.get('id') or data.get('order_id') or '')
    reference=str(data.get('reference_id') or '')
    with SessionLocal() as db:
        job = None
        if reference:
            keys = (Job.reference_key('dreamship',reference),reference)
            job = db.scalar(select(Job).where(Job.provider=='dreamship',Job.external_ref.in_(keys)))
        if not job and remote:job=db.scalar(select(Job).where(Job.provider=='dreamship',Job.remote_id==remote))
        if not job:raise HTTPException(404,detail='Unrecognized Dreamship order')
        if reference and reference != job.supplier_reference:
            raise HTTPException(409,detail='The Dreamship reference does not match the dispatch record.')
        job_id=job.id
    from .workflows import apply_provider_status
    key='ds:'+hashlib.sha256(body).hexdigest()
    from .providers import dreamship_shipments
    try:
        updated=apply_provider_status(job_id,str(data.get('status','')),dreamship_shipments(data),
                                      remote_id=remote or None,source='dreamship',event_key=key,accepted_at=data.get('accepted_at'))
    except WorkflowError as e:raise HTTPException(409,detail=str(e))
    return {'ok':True,'duplicate':not updated}

@app.post('/internal/sync')
async def internal_sync(request:Request):
    token=request.headers.get('X-Scheduler-Key','')
    if not settings.scheduler_key or not hmac.compare_digest(token,settings.scheduler_key):raise HTTPException(403)
    result={'orders':0,'shipments':None,'errors':[]}
    try:
        if settings.order_source == 'airtable':
            result['orders'] = sync_airtable().get('orders', 0)
        elif settings.order_source == 'shopify':
            result['orders'] = sync_orders(max_pages=8)
        else:
            raise ValueError('Unrecognized order source')
    except Exception as exc:
        result['errors'].append(settings.order_source + ':' + type(exc).__name__)
    result['shipments']=poll_tracking(max_jobs=100)
    return result

@app.exception_handler(401)
async def unauth(request,exc):
    if request.url.path.startswith('/webhooks') or request.url.path.startswith('/internal'):
        return JSONResponse({'detail':exc.detail},status_code=401)
    return redirect('/login')
