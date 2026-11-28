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


def test_airtable_delivery_is_scoped_to_order_and_trackings(auth):
    from app.airtable import build_orders
    from app.ingestion import record_order
    from app.models import TeeinblueFulfillment
    from app.shipment_evidence import refresh_delivery_exceptions
    from app.providers import Dreamship
    from unittest.mock import patch
    from .test_airtable import ORDER, ITEM
    from app.airtable import _columns, _tables
    from .test_airtable import SCHEMA
    maps = {k:_columns(k,t) for k,t in _tables(SCHEMA).items()}
    maps['orders'].update(shipment='Shipment Status', tracking='Tracking Number', fulfillment='Fulfillment Status',
                          cancelled='Canceled')
    def import_order(db, shipment, fulfillment_status='FULFILLED', canceled=''):
        rec = {**ORDER, 'fields':{**ORDER['fields'], 'Shipment Status':shipment,
               'Tracking Number':'00123456', 'Fulfillment Status':fulfillment_status, 'Canceled':canceled}}
        raw, _ = build_orders([rec],[ITEM],maps=maps)
        return record_order(db, raw[0], source='airtable')
    with SessionLocal.begin() as db:
        o = import_order(db, 'OUT_FOR_DELIVERY')
        assert fulfillment(o).key == 'shipped'
        o = import_order(db, 'DELIVERED')
        assert fulfillment(o).key == 'delivered'
        assert o.airtable_shipment.numbers == ['00123456']
        o = import_order(db, 'DELIVERED', 'PARTIAL')
        assert fulfillment(o).key != 'delivered'
        o = import_order(db, 'DELIVERED')
        line = {'item_id':o.items[0].id, 'status':'fulfilled', 'tracking':{
            n:{'number':n} for n in ['00123456','00888888']}}
        o.teeinblue_fulfillment = TeeinblueFulfillment(status='fulfilled', blocks_dispatch=True,
                                                       lines_json=json.dumps({'line':line}))
        db.flush()
        assert fulfillment(o).key == 'shipped' and 'all items' in fulfillment(o).issue
    with patch.object(Dreamship, 'delivered_by_reference', return_value={'00888888','OTHER-NUMBER'}) as lookup:
        assert refresh_delivery_exceptions(None) == {'checked':1,'errors':0}
        lookup.assert_called_once_with('#991111')
        assert refresh_delivery_exceptions(None) == {'checked':0,'errors':0}
    with SessionLocal.begin() as db:
        o = db.scalar(select(Order))
        assert fulfillment(o).key == 'delivered' and o.airtable_shipment.printer_delivered == ['00888888']
        oid = o.id
    client, _ = auth
    markup = client.get('/orders?stage=delivered').text
    assert 'milestone-delivered">Delivered' in markup and '#991111' in markup
    assert 'Delivered <span class="tab-count">(1)' in markup and 'Canceled <span class="tab-count">(0)' in markup
    assert 'milestone-delivered' in client.get(f'/orders/{oid}?preview=true').text
    with SessionLocal.begin() as db:
        o = import_order(db, 'DELIVERED', canceled='Canceled')
        assert fulfillment(o).key == 'canceled' and 'conflicts' in fulfillment(o).issue
    assert 'milestone-canceled">Canceled' in client.get('/orders?stage=canceled').text
    assert 'No orders match' in client.get('/orders?stage=delivered').text
