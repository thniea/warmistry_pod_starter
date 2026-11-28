import json
from types import SimpleNamespace

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Item, Job, Order
from app.order_list import listing
from app.order_readiness import check_next_order
from app.order_status import fulfillment
from .test_order_actions import pending


def test_five_filters_and_ready_require_current_checks(auth, automatic_checks):
    client, _ = auth
    oid, iid = pending()
    def ready_count():
        with SessionLocal() as db:
            report = listing(db, '', '', '', 'ready', 1)
            assert list(report['stages'].values()) == ['Ready','Sent','Shipped','Delivered','Canceled']
            return report['count']
    assert ready_count() == 0
    assert check_next_order() and ready_count() == 1
    assert not check_next_order()
    for suffix in ('', '?preview=true'):
        assert '>Ready</span>' in client.get(f'/orders/{oid}{suffix}').text
    with SessionLocal.begin() as db:
        item = db.get(Item, iid)
        item.quantity += 1
        assert db.scalar(select(Job)) is None and not item.reviewed
    assert ready_count() == 0
    automatic_checks['error'] = 'Duplicate shipment found'
    assert check_next_order() and ready_count() == 0
    with SessionLocal() as db:
        assert listing(db, '', 'attention', '', '', 1)['count'] == 1
        assert db.scalar(select(Job)) is None


def test_provider_receipts_split_parcels_and_cancellation():
    def item(i, provider):
        return SimpleNamespace(id=i, shopify_id=str(i), provider=provider, provider_hint=provider, remaining=1, quantity=1)
    def job(provider, status, *states, test=False):
        return SimpleNamespace(provider=provider, status=status, needs_attention=False,
                               submitted_snapshot=json.dumps({'test_order':test}),
                               tracking_json=json.dumps([{'number':str(i), 'status':s} for i,s in enumerate(states)]))
    o = SimpleNamespace(cancelled=False, payment='PAID', fulfillment='UNFULFILLED', teeinblue_fulfillment=None,
                        items=[item(1, 'dreamship'), item(2, 'printway')], jobs=[])
    ds = job('dreamship','production','pre_transit')
    o.jobs = [ds]
    assert fulfillment(o).key == 'sent' and '1 of 2' in fulfillment(o).detail
    ds.status = 'shipped'
    pw = job('printway', 'submitted')
    o.jobs.append(pw)
    assert fulfillment(o).key == 'sent' and '1 of 2 lines shipped' == fulfillment(o).detail
    pw.status = 'delivered'
    ds.tracking_json = '[{"number":"A","status":"delivered"},{"number":"B","status":"transit"}]'
    assert fulfillment(o).key == 'shipped'
    ds.tracking_json = '[{"number":"A","status":"delivered"},{"number":"B","status":"delivered"}]'
    assert fulfillment(o).key == 'delivered'
    pw.status = 'cancelled'
    assert fulfillment(o).key == 'delivered'
    ds.status = 'cancelled'
    assert fulfillment(o).key == 'canceled'
    o.jobs = [job('dreamship','shipped',test=True)]
    assert not fulfillment(o).key and fulfillment(o).issue
    o.jobs = [job('dreamship','uncertain')]
    assert not fulfillment(o).key and fulfillment(o).issue
    o.cancelled = True
    assert fulfillment(o).key == 'canceled'


def test_teeinblue_only_partial_and_complete():
    o = SimpleNamespace(cancelled=False, payment='PAID', fulfillment='UNFULFILLED', jobs=[], items=[],
                        teeinblue_fulfillment=SimpleNamespace(status='partially_sent', blocks_dispatch=True, lines_json='{}'))
    evidence = o.teeinblue_fulfillment
    evidence.lines_json = json.dumps({'1':{'status':'fulfilled'}, '2':{'status':'ready'}})
    assert fulfillment(o).key == 'sent'
    evidence.lines_json = json.dumps({'1':{'status':'fulfilled'}, '2':{'status':'fulfilled'}})
    assert fulfillment(o).key == 'shipped'
    evidence.status = 'cancelled'
    assert fulfillment(o).key == 'canceled'
