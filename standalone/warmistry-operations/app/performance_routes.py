from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .fulfillment_times import UTC, db_time, deadline, instant, record, record_service
from .models import Activity, FulfillmentTime, Order, User
from .provider_performance import NAMES, estimates, load_batches, risks, score

KINDS = {'delivery_due':'Original customer delivery deadline', 'handoff_due':'Agreed provider handoff deadline',
         'accepted':'Provider accepted order', 'handoff':'First carrier scan', 'delivered':'Carrier confirmed delivery','service':'Verified shipping service'}


def order_context(db, oid):
    batches = load_batches(db, {oid})
    entries = []
    for row in db.scalars(select(FulfillmentTime).where(FulfillmentTime.order_id == oid)
                          .order_by(FulfillmentTime.at, FulfillmentTime.provider)):
        local = db_time(row.at).astimezone(ZoneInfo(row.zone))
        stamp = local.strftime('%Y-%m-%d' if row.kind.endswith('_due') else '%Y-%m-%d %H:%M')
        entries.append((KINDS[row.kind], row.provider, row.parcel, stamp+' · '+row.zone, row.source))
    return dict(batches=batches, entries=entries)


def install(app, permit, guard, render, redirect, get_db):
    @app.get('/providers/performance')
    def performance(request: Request, provider:str='', category:str='', region:str='', sku:str='', days:int=90,
                    u: User=Depends(permit('reports','mapping')), db:Session=Depends(get_db)):
        if days not in (30,90,180,365):
            raise HTTPException(422,'Choose a supported period.')
        now = datetime.now(UTC)
        all_batches = load_batches(db)
        names = {**NAMES, **{b.provider:b.provider.title() for b in all_batches if b.provider not in NAMES}}
        groups = sorted({g for b in all_batches for g in b.groups})
        regions = sorted({b.region for b in all_batches if b.region})
        selected = [b for b in all_batches if (not provider or b.provider == provider)
                    and (not category or b.groups == {category})
                    and (not region or b.region == region) and (not sku or sku in b.skus)]
        forecasts = estimates(all_batches, now)
        queue = risks(selected, now)
        known = {(b.oid,b.provider) for _,b,_,_ in queue}
        for b in selected:
            f = forecasts.get((b.oid,b.provider))
            if f and f[2] > b.customer_due and (b.oid,b.provider) not in known:
                queue.append((b.customer_due,b,'Review expected delivery with provider','At risk by historical P90'))
        queue.sort(key=lambda x:(x[0],x[1].oid))
        return render(request,'provider_performance.html',dict(names=names,groups=groups,regions=regions,
                      category=category,provider=provider,region=region,sku=sku,days=days,queue=queue,
                      forecasts=forecasts,estimated=[b for b in selected if (b.oid,b.provider) in forecasts],scores=score(selected,days,now,[provider] if provider in names else names)),u)

    @app.post('/orders/{oid}/fulfillment-times')
    def add_time(oid:int, request:Request, kind:str=Form(...), provider:str=Form(''), parcel:str=Form(''),
                 day:str=Form(''), zone:str=Form(''), happened:str=Form(''), service:str=Form(''), evidence:str=Form(...),
                 csrf:str=Form(''), u:User=Depends(permit('mapping')), db:Session=Depends(get_db)):
        guard(request,csrf)
        order = db.get(Order, oid, with_for_update=True)
        if not order:
            raise HTTPException(404)
        if order.cancelled:
            raise HTTPException(409,'This order is canceled.')
        if kind not in KINDS or not 3 <= len(evidence.strip()) <= 140:
            raise HTTPException(422,'Choose an event and enter its evidence reference (3–140 characters).')
        if kind == 'delivery_due':
            provider, parcel = '', ''
        else:
            batch = next((b for b in load_batches(db,{oid}) if b.provider == provider and provider in NAMES), None)
            if not batch:
                raise HTTPException(422,'Choose a provider assigned to this live order.')
            parcel = parcel.strip().upper()
            if kind in ('handoff','delivered') and parcel not in batch.parcels:
                raise HTTPException(422,'Choose a tracking number already linked to this provider and order.')
            if kind in ('accepted','handoff_due'):
                parcel = ''
        if kind == 'service':
            if not record_service(db, oid, provider, service, evidence.strip()):
                raise HTTPException(409,'Enter a valid service that has not yet been recorded.')
            db.add(Activity(order_id=oid,actor=str(u.id),event='fulfillment_route',
                            detail=f'{provider} · {service.strip()[:100]} · {evidence.strip()}'))
            db.commit()
            return redirect(f'/orders/{oid}', 'Shipping service saved.')
        if kind.endswith('_due'):
            try:
                at = deadline(day, zone)
            except ValueError as exc:
                raise HTTPException(422,str(exc))
        else:
            at = instant(happened)
            if not at or at > datetime.now(UTC):
                raise HTTPException(422,'Enter a past event time with UTC offset (e.g. 2026-11-20T15:30:00-08:00).')
            zone = 'UTC'
        if not record(db, oid, provider, parcel, kind, at, evidence.strip(), zone):
            raise HTTPException(409,'This original deadline or an equal/earlier event is already recorded.')
        db.add(Activity(order_id=oid,actor=str(u.id),event='fulfillment_timing',detail=f'{KINDS[kind]} · {provider} · {at.isoformat()}'))
        db.commit()
        return redirect(f'/orders/{oid}', 'Fulfillment timing saved.')
