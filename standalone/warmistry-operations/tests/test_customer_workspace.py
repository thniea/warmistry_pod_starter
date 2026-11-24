from datetime import datetime, timezone
import re
from uuid import uuid4

from sqlalchemy import select

from app.customer_workspace import directory, profile
from app.db import SessionLocal
from app.ingestion import record_order
from app.models import Customer, CustomerEntry
from .test_ingestion import fixture_order


def raw(number, customer='a', day=1, amount='25.00', curr='USD'):
    data = fixture_order()
    data.update(id='order-'+number, name='#'+number, createdAt=f'2026-11-{day:02d}T18:00:00Z',
                updatedAt=f'2026-11-{day:02d}T19:00:00Z')
    data['customer'].update(id=customer, displayName='Customer '+customer)
    data['currentTotalPriceSet']['shopMoney'].update(amount=amount,currencyCode=curr)
    line = data['lineItems']['nodes'][0]
    line.update(id='line-'+number, title='Ornament')
    line['customAttributes'] = [{'key':'_customization_id','value':'cbd9c523-efe0-4d49-ad13-0d2e49ee4692'},
                               {'key':'Upload photo','value':'https://example.org/customer-picture.jpg'},
                               {'key':'_tib_design_link_1','value':'https://cdn.teeinblue.com/designs/front.png'}]
    return data


def test_customer_metrics_filters_and_customer_owned_assets(auth):
    client,_ = auth
    with SessionLocal.begin() as db:
        a = record_order(db,raw('A1',day=2))
        first, aid = a.id, a.customer_id
        other = raw('A2',day=3,amount='100')
        other['shippingAddress']['address1'] = '12 Example Lane'
        other['displayFinancialStatus'] = 'PARTIALLY_REFUNDED'
        other['netPaymentSet'] = {'shopMoney':{'amount':'70.01','currencyCode':'USD'}}
        record_order(db,other)
        other = raw('A3',day=4,curr='CAD',amount='30')
        record_order(db,other)
        other = raw('A4',day=5)
        other['cancelledAt'] = other['updatedAt']
        record_order(db,other)
        other = raw('B1','b',day=6)
        other['lineItems']['nodes'][0]['customAttributes'] = []
        other['displayFulfillmentStatus'] = 'FULFILLED'
        b = record_order(db,other)
        bid = b.customer_id
        metrics = profile(db,db.get(Customer,aid))
        assert metrics['spent'] == '30.00 CAD · 95.01 USD'
        assert metrics['count'] == 4 and metrics['cancelled'] == 1 and metrics['custom'] == 4
        assert '47.51 USD' in metrics['average'] and len(metrics['addresses']) == 2
        assert {a['kind'] for a in metrics['assets']} == {'Ảnh khách tải lên','File thiết kế'}
        assert metrics['last']['order'].name == '#A4'
        assert metrics['flags'] == ['Đã hủy đơn']
        def listing(**kwargs):
            args=dict(q='',group='',processing=False,complaint=False,start='',end='',sort='recent',size=10,page=1)
            args.update(kwargs)
            return directory(db,**args)
        assert listing(group='returning')['count'] == 1
        assert listing(group='new')['rows'][0]['customer'].id == bid
        assert listing(processing=True)['rows'][0]['customer'].id == aid and listing(processing=True)['count']==1
        assert listing(sort='spend')['rows'][0]['customer'].id == aid
        assert listing(complaint=True)['count'] == 0
        assert listing(start='2025-01-01',end='2025-02-01')['count'] == 0
    for cid, expected, absent in [(aid,'#A2','#B1'),(bid,'#B1','#A2')]:
        p = client.get(f'/customers/{cid}')
        assert p.status_code == 200 and expected in p.text and absent not in p.text
    assert 'customer-picture' not in client.get(f'/customers/{bid}').text
    assert client.get('/customers?size=10&sort=spend').status_code == 200


def test_notes_complaints_retries_author_and_data_isolation(auth):
    client, _ = auth
    with SessionLocal.begin() as db:
        o = record_order(db,raw('A1'))
        a, order = o.customer_id, o.id
        o = record_order(db,raw('B1','b'))
        b, ob = o.customer_id, o.id
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get(f'/customers/{a}').text).group(1)
    def submit(kind, cid=a, **values):
        payload = dict(kind=kind, body='Staff observation', csrf=csrf, request_id=str(uuid4()))
        return client.post(f'/customers/{cid}/entries',data={**payload,**values},follow_redirects=False)
    token = str(uuid4())
    for _ in range(2):
        assert submit('note', request_id=token, order_id='').status_code == 303
    assert submit('note', csrf='wrong').status_code == 403
    assert submit('complaint', order_id=ob).status_code == 422
    assert submit('complaint', order_id=order).status_code == 303
    assert submit('email_bounced').status_code == 303
    assert submit('email_sent').status_code == 303
    with SessionLocal() as db:
        notes = db.scalars(select(CustomerEntry).where(CustomerEntry.kind=='note')).all()
        assert len(notes) == 1 and notes[0].actor_name == 'Owner'
        case = db.scalar(select(CustomerEntry.id).where(CustomerEntry.kind=='complaint'))
    page = client.get('/customers?complaint=1').text
    assert f'href="/customers/{a}"' in page and f'href="/customers/{b}"' not in page
    assert 'Email bị trả lại' in page
    assert submit('resolved',cid=b,resolves_id=case).status_code == 422
    assert submit('resolved',resolves_id=case).status_code == 303
    assert submit('email_restored').status_code == 303
    assert f'href="/customers/{a}"' not in client.get('/customers?complaint=1').text
    with SessionLocal() as db:
        data = profile(db, db.get(Customer,a))
        assert data['complaint_orders']==1 and data['flags']==[]
        assert any(e['title']=='Đã gửi email thông báo' for e in data['timeline'])
    assert 'Staff observation' not in client.get(f'/customers/{b}').text


def test_pagination_and_latest_activity(auth):
    client,_=auth
    with SessionLocal.begin() as db:
        for idx in range(13):
            db.add(Customer(name=f'Customer {idx:02}',email=f'test{idx}@example.test',
                            created_at=datetime(2026,1,idx+1,12,tzinfo=timezone.utc)))
    p = client.get('/customers?size=10&sort=recent&start=2026-01-01&end=2026-01-13&page=2')
    assert p.status_code==200 and p.text.count('data-customer-row')==3
    assert 'Customer 00' in p.text and 'Customer 12' not in p.text
    assert 'size=10' in p.text and 'start=2026-01-01' in p.text
