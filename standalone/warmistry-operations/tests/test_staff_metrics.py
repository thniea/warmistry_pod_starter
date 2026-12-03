from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from app.dashboard_sales import SHOP_TIME
from app.db import SessionLocal
from app.ingestion import record_order, signature
from app.models import Activity, Customer, CustomerEntry, Order, OrderListSource, User
from app.staff_metrics import staff_directory_metrics, staff_kpis, staff_timeline
from .test_ingestion import fixture_order


def local(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=SHOP_TIME).astimezone(timezone.utc)


def event(db, actor, kind, at, order=None, detail=''):
    db.add(Activity(actor=actor, event=kind, order_id=order.id if order else None,
                    created_at=at, detail=detail))


def test_approval_cohorts_use_shop_dates_distinct_orders_and_tracked_rework():
    with SessionLocal.begin() as db:
        reviewer = db.scalar(select(User))
        rows = [Order(shopify_id=str(n), name=f'#TEST{n}') for n in range(3)]
        db.add_all(rows)
        db.flush()
        a, b, c = rows
        db.add(OrderListSource(order_id=a.id, placed_at=local(25, 0)))
        actor = str(reviewer.id)
        event(db, actor, 'review', local(25, 0, 12), a, 'QA approved item A [rework tracked]')
        event(db, actor, 'approval_rework', local(25, 0, 16), a)
        event(db, actor, 'review', local(25, 1), a, 'QA approved item A [rework tracked]')
        event(db, reviewer.email.upper(), 'review', local(24, 23, 59), b, 'QA approved item B [rework tracked]')
        event(db, actor, 'review', local(20, 13), c, 'Historical approval')
        event(db, actor, 'provider_proposal', local(24, 19), c)
        event(db, reviewer.email, 'provider_override', local(24, 20), c, 'Printway → Dreamship')
        event(db, reviewer.name, 'review', local(25, 2), c)  # display name alone is ambiguous
        event(db, 'system', 'provider_override', local(25, 2), c)
        end = local(25, 10)
        kpi = staff_kpis(db, reviewer, end)
        assert (kpi['today'], kpi['week'], kpi['month']) == (1, 2, 3)
        assert (kpi['timed_orders'], kpi['average_minutes']) == (1, 12)
        assert (kpi['reviewed_orders'], kpi['reworked_orders'], kpi['rework_rate']) == (2, 1, 50.0)
        assert kpi['overrides'] == 1
        summary = staff_directory_metrics(db, [reviewer], end)[reviewer.id]
        assert summary['week_orders'] == 3 and summary['last_action'] == 'Approved print file'
        # Legacy approvals alone carry no evidence of rework-tracking coverage.
        historical = staff_kpis(db, reviewer, local(21, 8))
        assert historical['month'] == 1 and historical['rework_rate'] is None


def test_filtered_timeline_links_order_and_customer_skips_unattributed_names():
    with SessionLocal.begin() as db:
        staff = db.scalar(select(User))
        c = Customer(shopify_id='cust', name='Sample')
        o = Order(shopify_id='oid', name='#TEST')
        db.add_all([c, o])
        db.flush()
        db.add(CustomerEntry(customer_id=c.id, actor_id=staff.id, actor_name=staff.name, kind='note',
                             body='Customer text', request_id='test1', created_at=local(25, 2)))
        event(db, str(staff.id), 'login', local(24, 23, 59))
        event(db, staff.email, 'provider_override', local(25, 0), o, 'Printway → Dreamship')
        event(db, 'system', 'review', local(25, 0), o)
        view = staff_timeline(db, staff, date_from='2026-11-25', date_to='2026-11-25', page_size=1)
        assert (view['total'], view['pages']) == (2, 2)
        assert view['rows'][0]['url'] == f'/customers/{c.id}'
        record = staff_timeline(db, staff, 'mapping', page_size=None)['rows'][0]
        assert record['object'] == '#TEST' and record['url'] == f'/orders/{o.id}'
        assert 'Printway → Dreamship' in record['action'] and record['result'] == 'Applied'
        assert staff_timeline(db, staff, 'login')['total'] == 1
        with pytest.raises(ValueError):
            staff_timeline(db, staff, date_from='2026-11-26', date_to='2026-11-25')


def test_source_update_reopens_only_a_pending_approved_item_once():
    with SessionLocal.begin() as db:
        reviewer = db.scalar(select(User))
        raw = fixture_order()
        order = record_order(db, raw)
        item = order.items[0]
        item.reviewed, item.reviewed_by, item.review_signature = True, reviewer.id, signature(item)
        node = raw['lineItems']['nodes'][0]
        node['title'] = 'Glass Heart Ornament'
        record_order(db, raw)
        record_order(db, raw)
        assert not item.reviewed
        query = select(func.count(Activity.id)).where(Activity.event == 'approval_rework',
                                                       Activity.order_id == order.id,
                                                       Activity.actor == str(reviewer.id))
        assert db.scalar(query) == 1
        item.reviewed, item.review_signature = True, signature(item)
        raw['displayFulfillmentStatus'] = 'FULFILLED'
        node['title'] = 'Reconciled source title'
        record_order(db, raw)
        assert db.scalar(query) == 1
