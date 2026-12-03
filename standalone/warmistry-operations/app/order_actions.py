"""Order-wide, version-bound staff decision and read-only preflight."""
import hashlib
import io
import json
import re

import httpx
from PIL import Image
from sqlalchemy import select

from .artwork_download import download_key
from .artwork_storage import read_artwork
from .artwork_gallery import design_cards
from .direct_fulfillment import check, PROVIDERS
from .config import settings
from .dispatch_policy import policy
from .dispatch_sources import reconcile_sources
from .ingestion import review_form_signature, signature
from .models import Activity, DirectSku, Item, Order, State, TeeinblueFulfillment
from .order_detail import ACCEPTED, contact
from .providers import artwork_manifest, ProviderError
from .printify_catalog import dispatch_setup, mapped_item
from .source_routing import CATALOG, get_routes, observed_providers, source_for, variant_profile


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def describe(db, order, permissions, actor_id, *, rules=None):
    rules = rules or policy(db)
    done = {job.provider for job in order.jobs if job.status in ACCEPTED}
    active = [item for item in order.items if item.remaining > 0 and item.provider not in done]
    sent = (order.fulfillment == 'FULFILLED' or
            bool(order.teeinblue_fulfillment and order.teeinblue_fulfillment.status in ('fulfilled', 'sent')) or
            bool(done and not active))
    groups = sorted({item.provider for item in active if item.provider in PROVIDERS})
    review = {'design_check','review'} <= permissions
    dispatch = 'dispatch_' + rules.mode in permissions
    approved = bool(active) and all(i.reviewed and i.review_signature == signature(i) for i in active)
    split = rules.separate_approver and not rules.test_mode
    mode = ''
    printify_setup = dispatch_setup() if 'printify' in groups else ''
    manual_printify = bool(printify_setup) and not sent
    if manual_printify:
        groups.remove('printify')
    if not sent and active and not manual_printify:
        if approved and dispatch and (not split or all(i.reviewed_by and i.reviewed_by != actor_id for i in active)):
            mode = 'send'
        elif review and not approved:
            mode = 'approve_send' if dispatch and not split else 'approve'
    routes = get_routes(db)
    observed = observed_providers(order)
    evidence = []
    for item in active:
        mapping = db.get(DirectSku, item.sku) if item.sku else None
        route = source_for(routes, item.sku) or {}
        evidence.append([item.id, review_form_signature(item), item.reviewed, item.reviewed_by, item.review_signature,
                         variant_profile(mapping) if mapping and mapping.confirmed else None, route.get('spec'),
                         route.get('print_areas'), route.get('changed'), item.provider_hint, observed.get(item.id)])
        if item.provider == 'printify':
            evidence[-1].append(mapped_item(db, item, mapping))
    version = digest([order.id, order.dispatch_reference, order.customer_name, order.customer_email, evidence,
                      order.cancelled, order.fulfillment, order.payment, rules.mode, rules.live_enabled, split, printify_setup,
                      [order.teeinblue_fulfillment.status, order.teeinblue_fulfillment.blocks_dispatch] if order.teeinblue_fulfillment else None,
                      [(job.id, job.status, job.needs_attention) for job in order.jobs]])
    return dict(active=active, groups=groups, sent=sent, mode=mode, manual_printify=manual_printify, printify_setup=printify_setup, rules=rules, check_version=version, version=digest([version, mode]),
                checked=[], blocked=False, warning=False, proof='')


def source_bytes(url, http):
    if not download_key(url):
        raise ValueError("Unverified source")
    limit = 32 * 1024 * 1024
    data = bytearray()
    with http.stream('GET', url) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes(65536):
            if len(data) + len(chunk) > limit:
                raise ValueError("File exceeds inspection limit")
            data.extend(chunk)
    return bytes(data)


def measure(db, file, http):
    kind, value = file
    data = read_artwork(value, db) if kind == 'override' else source_bytes(value, http)
    with Image.open(io.BytesIO(data)) as img:
        width, height = img.size
        density = img.info.get('dpi')
        dpi = round(min(density)) if isinstance(density, (list, tuple)) and len(density) == 2 else None
        img.verify()
    return width, height, dpi, hashlib.sha256(data).hexdigest()


def inspect(db, order, state):
    results = state['checked']
    stamps = []
    def row(label, detail, level='ok', fix=''):
        results.append(dict(label=label, detail=detail, level=level, fix=fix))
    rules = state['rules']
    if not state['active'] or state['sent']:
        return state
    if any(job.status not in ACCEPTED | {'ready'} or job.needs_attention for job in order.jobs):
        row('Warmistry dispatch', 'A previous dispatch requires reconciliation.', 'error', '#dispatch-records')
    for item in state['active']:
        if state['manual_printify'] and item.provider == 'printify':
            mapping = db.get(DirectSku, item.sku)
            if mapped_item(db, item, mapping):
                row('SKU mapping · ' + item.sku, f'Confirmed for Printify · variant {item.variant_id}.')
            else:
                row('SKU mapping · ' + item.sku, 'Verify the Printify product and variant.', 'error', f'#mapping-{item.id}')
    unsupported = next((i for i in state['active'] if i.provider not in PROVIDERS and i.provider != 'printify'), None)
    if unsupported is not None:
        item = unsupported
        from .models import CatalogProvider
        partner = db.get(CatalogProvider, item.provider) if item.provider else None
        detail = f'{partner.name} is catalog-only. Arrange fulfillment with the provider.' if partner else 'Assign a supported provider to every remaining line.'
        row('Provider assignment', detail, 'error', f'#mapping-{item.id}')
    address = contact(order)['validation']
    valid = address.startswith('✓') and bool(order.customer_name.strip() or json.loads(order.shipping_json or '{}').get('name'))
    shop = re.fullmatch(r'([a-z0-9-]+)\.myshopify\.com', settings.shop_domain)
    number = re.fullmatch(r'gid://shopify/Order/(\d+)', order.shopify_id)
    address_fix = f'https://admin.shopify.com/store/{shop[1]}/orders/{number[1]}' if settings.order_source == 'shopify' and shop and number else '#order-contact'
    row('Shipping address', address.lstrip('✓ ') if valid else 'Check the recipient, street, city, region and postal code.',
        'ok' if valid else 'error', '' if valid else address_fix)
    for p in state['groups']:
        lines = [i for i in state['active'] if i.provider == p]
        report = check(order, p, db, rules=rules, require_review=False)
        for item, status in zip(lines, report['items']):
            row('SKU mapping · ' + item.sku, 'Approved for ' + p.capitalize() if status['mapping_ok'] else 'Check mapping and required print areas.',
                'ok' if status['mapping_ok'] else 'error', '' if status['mapping_ok'] else f'#mapping-{item.id}')
        for message in report['errors']:
            row(p.capitalize(), message, 'error', f'#mapping-{lines[0].id}' if 'SKU ' in message else '#order-contact' if 'shipping' in message.lower() else '#order-tracking')
        if state['mode'] != 'approve' and ((rules.test_mode and p != 'dreamship') or (not rules.test_mode and not rules.live_enabled)):
            row('Dispatch mode', p.capitalize() + ' is disabled in test mode.' if rules.test_mode else 'Live dispatch is disabled.', 'error', '/integrations')
    with httpx.Client(timeout=8, follow_redirects=False) as http:
        for item in state['active']:
            route = source_for(get_routes(db), item.sku)
            mapping = db.get(DirectSku, item.sku) if item.sku else None
            try:
                manifest = artwork_manifest(item)
            except ProviderError:
                manifest = {}
            for card in design_cards(item, route, mapping):
                area = card['area']
                label = f"{item.sku} · {card['label']}"
                link = f'#item-{item.id}'
                if area not in manifest or not card['spec']:
                    row(label, 'Print file or verified print-area specifications missing.', 'error', link)
                    continue
                try:
                    w, h, target = (int(x) for x in card['spec'][3:6])
                    if min(w, h, target) <= 0:
                        raise ValueError
                    width, height, dpi, key = measure(db, manifest[area], http)
                except Exception:
                    row(label, 'Could not verify the file and its print-area specifications.', 'error', link)
                    continue
                stamps.append((item.id, area, key))
                if (width, height) != (w, h):
                    row(label, f'{width} × {height} px. This print area requires {w} × {h} px.', 'error', link)
                elif dpi is not None and dpi < target:
                    row(label, f'{width} × {height} px · embedded {dpi} DPI, template {target} DPI.', 'warning', link)
                else:
                    density = f'{dpi} DPI embedded' if dpi else f'{target} DPI at template size'
                    row(label, f'{width} × {height} px · {density}.')
        for name, error in reconcile_sources(order, state['groups'], http):
            row(name + (' · order and stock check' if name == 'Printify' else ' · duplicate check'),
                error or ('No prior submission found. Mapped variants are in stock.' if name == 'Printify' else 'No prior submission found.'), 'error' if error else 'ok',
                {'Airtable': '/integrations' if not settings.airtable_base_id else 'https://airtable.com/' + settings.airtable_base_id,
                 'Shopify': address_fix, 'Teeinblue': 'https://portal.teeinblue.com/',
                 'Printify': 'https://printify.com/app/orders', 'Merchize': 'https://seller.merchize.com/', 'Dreamship': 'https://app.dreamship.com/', 'Printway': 'https://printway.io/app/login'}.get(name, '#order-tracking') if error else '')
    approvals = {}
    for item in state['active']:
        mapping = db.get(DirectSku, item.sku) if item.sku else None
        route = source_for(get_routes(db), item.sku) or {}
        approvals[item.id] = digest([review_form_signature(item), order.customer_name, order.customer_email,
                                     variant_profile(mapping) if mapping else None, route.get('print_areas'),
                                     [entry for entry in stamps if entry[0] == item.id]])
        if not item.reviewed:
            continue
        previous = db.scalar(select(Activity.detail).where(Activity.order_id == order.id,
            Activity.event == 'approval_evidence', Activity.detail.like(f'{item.id} %')).order_by(Activity.id.desc()).limit(1))
        if previous and previous != f'{item.id} {approvals[item.id]}':
            row(item.sku, 'Approval evidence changed. Return the file for correction and review again.', 'error', f'#review-{item.id}')
    state['approvals'] = approvals
    state['blocked'] = any(result['level'] == 'error' for result in results)
    state['warning'] = any(result['level'] == 'warning' for result in results)
    state['proof'] = digest([state['version'], results, stamps])
    return state



def decide(order_id, actor_id, token, reviewed_version, proof, reason, *, printify_consent=False):
    """Repeat external reads before acquiring database write locks. Recheck the
    reviewed version under those locks and claim every shipment before sending."""
    from . import rbac
    from .db import SessionLocal
    from .team_accounts import session_user
    from .workflows import WorkflowError, claim_dispatch, finish_dispatch, review_item
    from .order_detail import item_work

    def current(db, locked=False):
        actor = session_user(db, actor_id, token)
        if not actor:
            raise WorkflowError('Your session has expired.')
        order = db.get(Order, order_id, with_for_update=locked)
        if not order:
            raise WorkflowError('Order not found.')
        if locked:
            db.scalars(select(Item).where(Item.order_id == order_id).order_by(Item.id).with_for_update()).all()
            db.scalars(select(DirectSku).where(DirectSku.shopify_sku.in_([i.sku for i in order.items]))
                       .order_by(DirectSku.shopify_sku).with_for_update()).all()
            db.get(State, CATALOG, with_for_update=True)
            db.get(TeeinblueFulfillment, order_id, with_for_update=True)
        permissions = rbac.matrix(db)[rbac.normalize_role(actor.role)]
        state = describe(db, order, permissions, actor_id)
        if not state['mode'] or reviewed_version != state['version']:
            raise WorkflowError('The order, permissions or dispatch mode changed. Reload and review the current order.')
        return order, state

    with SessionLocal() as db:
        order, state = current(db)
        from datetime import datetime, timezone
        from .order_readiness import remember
        started = datetime.now(timezone.utc)
        inspect(db, order, state)
        remember(db, order, state, started)
        db.commit()
        failures = [r['detail'] for r in state['checked'] if r['level'] == 'error']
        if failures:
            raise WorkflowError('Dispatch blocked. ' + failures[0])
        if proof != state['proof']:
            raise WorkflowError('The print file or checks changed. Review the refreshed checklist.')
        reason = reason.strip()
        if state['warning'] and not 1 <= len(reason) <= 500:
            raise WorkflowError('Enter a reason for accepting the print warning (up to 500 characters).')
        approvals = state['approvals']
        checked = state['checked']

    claims = []
    with SessionLocal.begin() as db:
        rbac.lock_access_changes(db)
        policy(db, lock=True)
        order, state = current(db, locked=True)
        if 'printify' in state['groups'] and state['mode'] != 'approve' and not printify_consent:
            raise WorkflowError('Confirm the live Printify order and its production settings.')
        for item in state['active']:
            if state['mode'] != 'send' and not (item.reviewed and item.review_signature == signature(item)):
                route = source_for(get_routes(db), item.sku)
                cards = design_cards(item, route, db.get(DirectSku, item.sku))
                key = item_work(item, set(), True, cards)['key']
                db.add(Activity(order_id=order_id, actor=str(actor_id), event='design_checked', detail=key))
                review_item(db, item.id, actor_id)
                db.add(Activity(order_id=order_id, actor=str(actor_id), event='approval_evidence',
                                detail=f'{item.id} {approvals[item.id]}'))
        db.add(Activity(order_id=order_id, actor=str(actor_id), event='preflight_verified',
                        detail=' · '.join(r['label'] for r in checked)))
        if any(r['level'] == 'warning' for r in checked):
            db.add(Activity(order_id=order_id, actor=str(actor_id), event='print_warning_accepted',
                            detail=reason))
        if state['mode'] != 'approve':
            for p in state['groups']:
                claims.append(claim_dispatch(db, order, p, actor_id, state['rules'], printify_consent=printify_consent))
                db.add(Activity(order_id=order_id, actor=str(actor_id), event='dispatch_requested',
                                detail=f'{p.capitalize()} · {order.dispatch_reference}'))
    if not claims:
        return 'Print files approved. An authorized sender can now release the order.'
    failures = []
    for claim in claims:
        try:
            finish_dispatch(*claim)
        except WorkflowError as exc:
            failures.append(str(exc))
    return ' '.join(failures) if failures else 'Provider submission confirmed.'
