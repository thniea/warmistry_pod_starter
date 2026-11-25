"""Staff workbench for a single order. All progress is derived from saved evidence."""
import hashlib
import re
from itertools import groupby

from sqlalchemy import select

from .artwork_gallery import edit_lock
from .customer_workspace import display_phone, when
from .ingestion import customer_fields, j, obj, observed_fields, signature, shipping_phone
from .models import Activity
from .providers import artwork_manifest, ProviderError
from .tracking import drawer_shipments

PAYMENT = {'PAID':'Đã thanh toán', 'PENDING':'Chờ thanh toán', 'AUTHORIZED':'Đã ủy quyền',
           'PARTIALLY_PAID':'Thanh toán một phần', 'REFUNDED':'Đã hoàn tiền',
           'PARTIALLY_REFUNDED':'Đã hoàn tiền một phần', 'VOIDED':'Đã hủy thanh toán',
           'EXPIRED':'Hết hạn'}
FULFILLMENT = {'UNFULFILLED':'Chưa hoàn tất', 'FULFILLED':'Đã hoàn tất',
               'PARTIALLY_FULFILLED':'Đã hoàn tất một phần', 'ON_HOLD':'Tạm giữ',
               'IN_PROGRESS':'Đang xử lý', 'SCHEDULED':'Đã lên lịch', 'OPEN':'Đang mở'}
STEPS = ('Kiểm tra thiết kế', 'Xác nhận xưởng', 'Duyệt file in', 'Gửi xưởng', 'Tracking')
ACCEPTED = {'submitted','accepted','production','partial','shipped','delivered'}


def chips(variant):
    result = []
    for part in re.split(r'\s*/\s*', variant or ''):
        part = part.strip()
        if not part or part.lower() in ('default', 'default title'):
            continue
        size = re.fullmatch(r'([\d.]+)\s*[x×]\s*([\d.]+)\s*(?:inches|in|inch|")', part, re.I)
        label = f'{size[1]}×{size[2]} in' if size else (part.capitalize() if part.isupper() else part)
        if label not in result:
            result.append(label)
    return result


def item_work(item, checked_keys, mapping_ok, cards):
    fields = customer_fields(obj(item.properties_json, []))
    fields += [field for field in observed_fields(item) if field not in fields]
    try:
        manifest = artwork_manifest(item)
    except ProviderError:
        manifest = {}
    required = sorted(c['area'] for c in cards if c['area'])
    complete = bool(manifest) and set(required) == set(manifest)
    digest = hashlib.sha256(j([item.id, item.sku, item.title, item.variant, item.quantity, fields, manifest, required,
                               sorted((a.area, a.sha256) for a in item.artwork_overrides)]).encode()).hexdigest()
    key = f'{item.id} {digest}'
    approved = item.reviewed and item.review_signature == signature(item)
    return dict(key=key, checked=complete and (approved or key in checked_keys), files=complete,
                mapped=mapping_ok, approved=approved, fields=fields, chips=chips(item.variant),
                locked=edit_lock(item, item.order))


def checked_keys(db, order_id):
    return set(db.scalars(select(Activity.detail).where(Activity.order_id == order_id,
                                                         Activity.event == 'design_checked')))


def progress(order, work, inspections, parcels, test_mode, live_enabled):
    obs = order.teeinblue_fulfillment
    tib = obs.status if obs else ''
    relevant = [i for i in order.items if i.remaining > 0] or list(order.items)
    sent_providers = {job.provider for job in order.jobs if job.status in ACCEPTED
                      and not obj(job.submitted_snapshot, {}).get('test_order')}
    sent = (tib in ('sent','fulfilled') or order.fulfillment == 'FULFILLED'
            or bool(relevant) and all(i.provider in sent_providers for i in relevant))
    tracked = any(not p['test'] for p in parcels)
    done = [bool(relevant) and all(work[i.id][k] for i in relevant) for k in ('checked','mapped','approved')]
    done += [sent, tracked]
    index, target, message = None, 'dispatch', ''
    if order.cancelled or tib == 'cancelled':
        message = 'Đơn đã hủy. Xem lịch sử xử lý.'
        target = 'history'
    elif any(job.needs_attention or job.status in ('uncertain','attention','cancelled') for job in order.jobs):
        message = 'Đối soát trạng thái với xưởng.'
    elif any(job.status == 'creating' for job in order.jobs):
        message = 'Đang chờ xưởng phản hồi lệnh gửi.'
    elif sent:
        index, target = 4, 'order-tracking'
        message = 'Xem hành trình vận chuyển.' if tracked else 'Đã gửi xưởng. Chờ mã vận đơn.'
    elif tib in ('partial','partially_sent','partially_sending') or order.fulfillment == 'PARTIALLY_FULFILLED':
        target, message = 'order-tracking', 'Đối soát các dòng đã gửi và trạng thái từ nguồn.'
    elif obs and obs.blocks_dispatch or order.fulfillment not in ('','UNFULFILLED'):
        target, message = 'order-tracking', 'Đối soát trạng thái xử lý từ nguồn trước khi tiếp tục.'
    elif any(job.status != 'ready' for job in order.jobs):
        message = 'Đối soát lệnh gửi đã ghi nhận tại từng xưởng.'
    elif not relevant or all(i.remaining <= 0 for i in relevant):
        target, message = 'history', 'Xem lịch sử. Đơn không còn sản phẩm cần xử lý.'
    else:
        for n, key in enumerate(('checked', 'mapped', 'approved')):
            first = next((i for i in relevant if not work[i.id][key]), None)
            if first:
                index = n
                target = ('item-', 'mapping-', 'review-')[n] + str(first.id)
                message = ('Đối chiếu file in với tùy chỉnh của khách.' if work[first.id]['files']
                           else 'Kiểm tra file in còn thiếu hoặc chưa ghép đúng vùng.') if n == 0 else (
                           'Đối chiếu và xác nhận mapping xưởng.' if n == 1 else 'Duyệt file in cho sản phẩm đã kiểm tra.')
                break
        else:
            index = 3
            can_send = any(inspections[p]['ok'] and ((test_mode and p == 'dreamship') or live_enabled)
                           for p in inspections)
            message = ('Xác nhận gửi đơn thử.' if test_mode else 'Xác nhận gửi đơn đến xưởng.') if can_send else 'Kiểm tra điều kiện gửi xưởng đang bị khóa.'
    return dict(steps=[dict(label=s, done=done[n], active=n==index and not done[n]) for n,s in enumerate(STEPS)],
                message=message, target=target)


def contact(order):
    raw = obj(order.shipping_json, {})
    ship = dict(raw) if isinstance(raw, dict) else {}
    country = ship.get('countryCodeV2') or ship.get('country_code') or ship.get('countryCode') or ship.get('country') or ''
    region = ship.get('provinceCode') or ship.get('province_code') or ship.get('province') or ship.get('state') or ''
    city, postal = (ship.get('city') or '').strip(), (ship.get('zip') or ship.get('postal_code') or '').strip()
    usa = country.upper() in ('US','USA','UNITED STATES','UNITED STATES OF AMERICA')
    if usa and str(region).upper() in ('MO','IL','MISSOURI','ILLINOIS') and city.casefold() == 'o fallon':
        city = "O'Fallon"
    parts = [ship.get('name') or order.customer_name, ship.get('address1'), ship.get('address2'),
             ', '.join(filter(None,[city, ' '.join(filter(None,[region,postal]))])), country]
    required = [(ship.get('address1'),'đường'),(city,'thành phố'),(country,'quốc gia')]
    if usa:
        required.extend([(region,'bang'),(postal,'ZIP')])
    missing = [label for value,label in required if not value]
    if missing:
        validation = 'Cần bổ sung địa chỉ · ' + ', '.join(missing)
    elif usa and not re.fullmatch(r'\d{5}(?:-\d{4})?',postal):
        validation = 'Cần kiểm tra định dạng ZIP của Mỹ.'
    else:
        validation = '✓ Đủ trường địa chỉ' + (' và đúng định dạng ZIP' if usa else '') + ' · Chưa xác minh khả năng giao hàng.'
    phone = display_phone(shipping_phone(ship),country)
    digits = re.sub(r'\D','',phone)
    email = order.customer_email or ''
    local, at, domain = email.partition('@')
    return dict(address='\n'.join(x for x in parts if x), validation=validation, phone=phone, email=email,
                masked_email=(local[:1]+'•••'+at+domain if at else '•••') if email else '',
                masked_phone=(('+1 ' if phone.startswith('+1 ') else '')+'•••-•••-'+digits[-4:] if len(digits)>4 else '•••') if digits else '')


def page_context(db, order, inspections, galleries, test_mode, live_enabled):
    rows = {x['item_id']:x for report in inspections.values() for x in report['items']}
    checked = checked_keys(db, order.id)
    work = {i.id:item_work(i, checked, rows.get(i.id, {}).get('mapping_ok',False), galleries[i.id]) for i in order.items}
    base = select(Activity).where(Activity.order_id == order.id).order_by(Activity.created_at.desc(),Activity.id.desc())
    notes = db.scalars(base.where(Activity.event == 'order_note')).all()
    legacy = db.scalars(base.where(Activity.event == 'note').limit(1)).first() if order.internal_note else None
    events = db.scalars(base.limit(35)).all()
    log = [(group[0], len(group)) for _, grouped in groupby(events, key=lambda e:(e.event,e.actor,e.detail))
           for group in [list(grouped)]]
    parcels = drawer_shipments(order)
    return dict(work=work, flow=progress(order, work, inspections, parcels, test_mode, live_enabled), parcels=parcels,
                contact=contact(order), notes=notes, legacy=legacy, history=log, when=when,
                paid=PAYMENT.get(order.payment,order.payment), fulfillment=FULFILLMENT.get(order.fulfillment,order.fulfillment))
