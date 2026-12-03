import json
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.db import SessionLocal
from app.fulfillment_times import UTC, db_time, deadline, import_promise, record
from app.models import Activity, FulfillmentTime, Item, Job, Order, TeeinblueFulfillment
from app.performance_history import backfill
from app.provider_performance import Batch, Parcel, estimates, load_batches, overview_risks, risks, score
from app.workflows import apply_provider_status

NOW = datetime(2025,12,10,18,tzinfo=UTC)


def order(db, name='#WIT-T', provider='dreamship', canceled=False):
    o = Order(name=name,shopify_id=name,cancelled=canceled,
              shipping_json=json.dumps({'countryCodeV2':'US','provinceCode':'CA'}))
    db.add(o)
    db.flush()
    db.add(Item(order_id=o.id,shopify_id=name+'-1',title='Ceramic ornament',provider=provider,quantity=3,sku='AAA'))
    return o.id


def test_dst_and_immutable_import():
    assert deadline('2025-03-09','America/Los_Angeles').hour == 6
    assert deadline('2025-11-02','America/Los_Angeles').hour == 7
    with SessionLocal.begin() as db:
        oid = order(db)
        day = {'promised_delivery_date':'2025-12-11'}
        import_promise(db,oid,day,'airtable')
        assert not db.scalars(select(FulfillmentTime)).all()
        import_promise(db,oid,{**day,'delivery_timezone':'America/New_York'},'airtable')
        import_promise(db,oid,{'promised_delivery_date':'2026-01-05','delivery_timezone':'UTC'},'airtable')
        fact = db.scalars(select(FulfillmentTime)).one()
        assert db_time(fact.at) == deadline('2025-12-11','America/New_York')


def test_out_of_order_retries_do_not_create_times_from_labels():
    with SessionLocal.begin() as db:
        oid = order(db)
        j=Job(order_id=oid,provider='dreamship',status='submitted',external_ref='ds:1',remote_id='11')
        db.add(j); db.flush(); jid=j.id
    apply_provider_status(jid,'accepted',[{'number':'001','created_at':NOW.isoformat()}],'11')
    with SessionLocal() as db:
        assert db.scalars(select(FulfillmentTime)).all() == []
    later = NOW-timedelta(days=2)
    earlier = NOW-timedelta(days=3)
    for handoff in (later, earlier, later):
        apply_provider_status(jid,'delivered',[{'number':'001','carrier_accepted_at':handoff.isoformat(),
                              'delivered_at':NOW.isoformat()}],'11',accepted_at=(earlier-timedelta(days=1)).isoformat())
    with SessionLocal() as db:
        facts=db.scalars(select(FulfillmentTime)).all()
        assert len(facts)==3
        b, = load_batches(db)
        assert b.parcels['001'].handoff == earlier and b.stage=='delivered'
        assert score([b],30,NOW,['dreamship'])[0]['spans']['production']==(1,1,1)


def test_split_source_receipts_sample_coverage_and_live_risk():
    with SessionLocal.begin() as db:
        oid = order(db)
        oid2 = order(db,'#WIT-X',canceled=True)
        oid3 = order(db,'#WIT-TEST')
        db.add(Job(order_id=oid3,provider='dreamship',status='submitted',external_ref='t',
                   submitted_snapshot=json.dumps({'test_order':True})))
        line = {'provider':'dreamship','status':'sent','dreamship_receipt':{'status':'partial','parcels':[]},
                'tracking':{'A':{'number':'A','status':'delivered','delivered_at':(NOW-timedelta(days=2)).isoformat()},
                            'B':{'number':'B','status':'transit'}}}
        db.add(TeeinblueFulfillment(order_id=oid,status='partial',lines_json=json.dumps({'a':line,'b':line})))
        for i in (oid,oid2,oid3):
            record(db,i,'','','delivery_due',NOW-timedelta(days=1),'source')
        rows=load_batches(db)
        assert len(rows)==1 and len(rows[0].parcels)==2 and rows[0].units==3
        assert score(rows,30,NOW,['dreamship'])[0]['rated']['delivered']==[1,1,2]
        assert [b.oid for _,b,_,_ in overview_risks(db,NOW)]==[oid]


def test_forecasts_require_matching_printer_lane_service_and_sample():
    def sample(i):
        b=Batch(i,'Example','printify','US-CA',groups={'Ornaments'},printers={'39'},live=True,
                service='1',accepted=NOW-timedelta(days=10),stages=['delivered'])
        b.parcels={'P':Parcel('P','delivered',handoff=NOW-timedelta(days=7),delivered=NOW-timedelta(days=5))}
        return b
    history=[sample(i) for i in range(10)]
    open_order=sample(20)
    open_order.stages=['shipped']
    open_order.parcels={'P':Parcel('P','shipped',handoff=NOW-timedelta(days=1))}
    open_order.customer_due=NOW+timedelta(days=2)
    rows=history+[open_order]
    assert estimates(rows,NOW)[20,'printify'][:2] == (100,10)
    history[0].printers={'42'}
    assert not estimates(rows,NOW)
    history[0].printers={'39'}
    history[0].service='express'
    assert not estimates(rows,NOW)


def test_deadline_editor_and_report(auth):
    client,_=auth
    with SessionLocal.begin() as db:
        oid=order(db)
    page=client.get(f'/orders/{oid}')
    assert page.status_code==200 and 'Fulfillment timing' in page.text
    csrf=re.search('name="csrf" value="([^"]+)"',page.text).group(1)
    path=f'/orders/{oid}/fulfillment-times'
    fields={'kind':'delivery_due','day':'2025-12-11','zone':'America/New_York','evidence':'Order confirmation'}
    assert client.post(path,data=fields).status_code==403
    assert client.post(path,data={**fields,'csrf':csrf},follow_redirects=False).status_code==303
    assert client.post(path,data={**fields,'csrf':csrf}).status_code==409
    assert client.post(path,data={**fields,'kind':'handoff','provider':'dreamship','parcel':'wrong','csrf':csrf}).status_code==422
    page=client.get('/providers/performance?provider=dreamship&category=Ornaments')
    assert page.status_code==200 and '#WIT-T' in page.text and 'Past due' in page.text
    assert client.get('/providers/performance?days=1').status_code==422
    with SessionLocal() as db:
        assert len(db.scalars(select(Activity).where(Activity.event=='fulfillment_timing')).all()) == 1


def test_history_backfill_reads_only_once(monkeypatch):
    fake=SimpleNamespace(get=lambda j:{'remote_id':j.remote_id,'shipments':[
        {'number':'P','delivered_at':NOW.isoformat()}]})
    monkeypatch.setattr('app.performance_history.adapter',lambda *args:fake)
    with SessionLocal.begin() as db:
        oid=order(db)
        db.add(Job(order_id=oid,provider='dreamship',status='delivered',remote_id='11',external_ref='t'))
    assert backfill(['dreamship']) == {'checked':1,'failed':0}
    assert backfill(['dreamship']) == {'checked':0,'failed':0}
    with SessionLocal() as db:
        assert db.scalars(select(FulfillmentTime.kind)).one() == 'delivered'


def test_observed_weekly_output_counts_each_split_batch_only_once():
    batches = []
    for i in range(3):
        handoff = NOW-timedelta(weeks=i+1)
        b = Batch(i,'Historical','dreamship','US-CA',units=4,stages=['shipped'])
        b.parcels = {n:Parcel(n,'shipped',handoff=handoff) for n in ('A','B')}
        batches.append(b)
    batches.append(Batch(4,'Open','dreamship','US-CA',units=6,live=True))
    row = score(batches,90,NOW,['dreamship'])[0]
    assert (row['weekly_rate'],row['backlog_weeks'],row['throughput']) == (3,2,12)
    assert score(batches[1:],90,NOW,['dreamship'])[0]['weekly_rate'] is None


def test_verified_service_applies_to_imported_lane_and_cannot_be_replaced():
    from app.fulfillment_times import record_service
    with SessionLocal.begin() as db:
        oid=order(db,provider='merchize')
        assert record_service(db,oid,'merchize','Standard','Provider receipt')
        assert not record_service(db,oid,'merchize','Express','Later edit')
        assert load_batches(db,{oid})[0].service == 'standard'
