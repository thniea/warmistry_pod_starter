"""Read-only evidence used before staff can release a shipment."""
from decimal import Decimal, InvalidOperation

from . import airtable
from . import teeinblue as tib
from .config import settings
from .providers import Dreamship, Printway
from .shopify import Shopify


class CheckFailed(ValueError):
    pass


def shopify_check(order, http):
    if not tib._order_number(order):
        raise CheckFailed("Shopify order ID missing. Sync the order.")
    query = """query($id:ID!){order(id:$id){id name cancelledAt displayFinancialStatus
        displayFulfillmentStatus fulfillments(first:1){id status}}}"""
    data = Shopify(http).graph(query, {'id': order.shopify_id}).get('order')
    if not data or data.get('id') != order.shopify_id or data.get('name') != order.dispatch_reference:
        raise CheckFailed("Shopify could not verify this order's identity.")
    if data.get('displayFinancialStatus') != 'PAID' or data.get('cancelledAt'):
        raise CheckFailed("Shopify reports an unpaid or cancelled order.")
    if data.get('displayFulfillmentStatus') != 'UNFULFILLED' or data.get('fulfillments') != []:
        raise CheckFailed("Shopify fulfillment is active or could not be ruled out.")


def airtable_check(order, http):
    platform_id = tib._order_number(order)
    reference = order.dispatch_reference.removeprefix('#')
    if not platform_id or not reference:
        raise CheckFailed("Airtable order ID or order number missing. Reconcile the order.")
    try:
        fields = airtable.Airtable(http, retry_rate_limit=False).dispatch_record(platform_id, reference)
    except airtable.AirtableError as exc:
        raise CheckFailed(str(exc)) from exc
    if (tib._shopify_id(fields['id']) != platform_id or
            fields['number'].removeprefix('#') != reference):
        raise CheckFailed("Airtable order ID and order number do not match this order.")
    if airtable._paid(fields['payment']) != 'PAID' or fields.get('cancelled', '').casefold() not in ('', 'false', 'no', '0'):
        raise CheckFailed("Airtable reports an unpaid or cancelled order.")
    try:
        refund = Decimal(fields.get('refunded') or '0')
    except InvalidOperation:
        refund = None
    if refund is None or not refund.is_finite() or refund != 0:
        raise CheckFailed("Airtable reports a refund or an unverified refund amount.")
    if fields['fulfillment'].casefold() != 'unfulfilled':
        raise CheckFailed("Airtable must confirm this order is unfulfilled.")
    if (fields.get('shipment', '').casefold() not in ('', 'unfulfilled', 'unshipped', 'not shipped', 'pending') or
            any(fields.get(key) for key in ('tracking', 'tracking_url', 'shipped_at'))):
        raise CheckFailed("Airtable has shipment or tracking information. Reconcile before sending.")


def teeinblue_check(order, http):
    if not settings.teeinblue_api_key or not settings.teeinblue_order_url_template:
        raise CheckFailed("The web service needs the Teeinblue Seller API key and order detail URL.")
    if not tib._order_number(order):
        raise CheckFailed("Teeinblue cannot identify the source order. Reconcile its order ID.")
    response = http.get(tib._url(tib._order_number(order)),
                        headers={'Authorization': 'Bearer ' + settings.teeinblue_api_key, 'Accept': 'application/json'})
    response.raise_for_status()
    doc = tib._document(response.json())
    if not tib._verified_document(doc, order):
        raise CheckFailed("Teeinblue could not verify this order's identity.")
    status = tib._fulfillment_status(doc.get('tib_status'), tib.ORDER_TIB_STATUS)
    store = tib._fulfillment_status(doc.get('fulfillment_status'))
    if status != 'ready' or tib.FULFILLMENT_RANK[store] >= 3:
        raise CheckFailed("Teeinblue does not report this order as ready and unsent.")
    rows = tib._matched_lines(order, doc)
    if {item.id for _, item in rows if item} != {item.id for item in order.items if item.remaining > 0} or any(item is None for _, item in rows):
        raise CheckFailed("Teeinblue line items could not be fully reconciled.")
    for line, _ in rows:
        stage = tib._fulfillment_status(line.get('status'), tib.LINE_TIB_STATUS)
        if (stage != 'ready' or line.get('tracking_number') or line.get('tracking_url') or
                line.get('is_fulfilled') or tib.FULFILLMENT_RANK[tib._fulfillment_status(line.get('fulfillment_status'))] >= 3):
            raise CheckFailed("Teeinblue has a line with tracking, a submission or an unverified status.")


def dreamship_check(ref, http):
    supplier = Dreamship(http)
    # Check both literal reference formats used by merchant and channel imports.
    for value in (ref, ref.lstrip('#')):
        result = supplier._request('GET', supplier.base + '/orders/', headers=supplier.headers(),
                                   params={'reference_id': value, 'limit': 1})
        rows = result.get('data')
        paging = result.get('paging')
        if not isinstance(rows, list) or not isinstance(paging, dict) or type(paging.get('count')) is not int:
            raise CheckFailed("Dreamship returned an unverified search result.")
        if any(str(row.get('reference_id', '')).lstrip('#') == ref.lstrip('#') for row in rows):
            raise CheckFailed("An order with this reference already exists at Dreamship.")
        if rows or paging['count'] != 0 or 'next' not in paging or paging['next'] is not None:
            raise CheckFailed("Dreamship did not confirm an empty search for this reference.")


def printway_check(ref, http):
    supplier = Printway(http)
    detail_path = supplier.configured_path('PRINTWAY_DETAIL_PATH')
    if '{id}' in detail_path:
        raise CheckFailed("Configure the Printway detail endpoint that searches by order name.")
    key = ref.removeprefix('#')
    for reference in dict.fromkeys((ref, key)):
        response = http.request('GET', supplier.base + detail_path, headers=supplier.headers(),
                                json={'order_name': reference})
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict) or body.get('success') is not True:
            raise CheckFailed("Printway did not confirm the order-name search.")
        rows = body.get('data')
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            raise CheckFailed("Printway returned an unverified order detail response.")
        if any(isinstance(row, dict) and row.get('pw_order_id') and
               str(row.get('order_name', '')).removeprefix('#').casefold() == key.casefold()
               for row in rows):
            raise CheckFailed("An order with this reference already exists at Printway.")
        if rows:
            raise CheckFailed("Printway returned a different or incomplete order. Reconcile before sending.")



def printify_check(ref, http, platform_id=''):
    from .printify_catalog import read, shop_path
    import re
    key = ref.lstrip('#').casefold()
    if not key:
        raise CheckFailed('Missing Printify order reference.')
    legacy_title = re.compile(r'^API\s+#?' + re.escape(key) + r'(?=\s*-|$)', re.I)
    page, limit, seen = 1, 50, set()
    while True:
        result = read(shop_path('orders.json'), params={'page': page, 'limit': limit}, client=http)
        if not isinstance(result, dict) or result.get('current_page') != page or not isinstance(result.get('data'), list):
            raise CheckFailed('Printify returned an incomplete order list.')
        rows = result['data']
        for order in rows:
            remote = order['id']
            if not remote or remote in seen:
                raise CheckFailed('The Printify order list changed. Recheck before sending.')
            seen.add(remote)
            meta = order.get('metadata') or {}
            refs = (order.get('external_id'), order.get('label'), meta.get('shop_order_id'), meta.get('shop_order_label'))
            titles = ((line.get('metadata') or {}).get('title') or '' for line in order['line_items'])
            if (any(str(r).lstrip('#').casefold() == key for r in refs if r) or
                    (platform_id and str(meta.get('shop_order_id')) == platform_id) or any(legacy_title.match(t) for t in titles)):
                raise CheckFailed('An order with this reference already exists at Printify.')
        last = result.get('last_page')
        if (last is not None and page == last) or (last is None and len(rows) < limit):
            if result.get('total', len(seen)) != len(seen):
                raise CheckFailed('Printify did not return all orders. Recheck before sending.')
            return
        if not rows or (last is not None and (type(last) is not int or last < page)):
            raise CheckFailed('Printify returned inconsistent pagination.')
        page += 1


def printify_order_check(order, http):
    from .printify_catalog import read
    printify_check(order.dispatch_reference, http, tib._order_number(order))
    variants = {}
    for line in order.items:
        if line.provider == 'printify' and line.remaining > 0:
            if not all(v.isdigit() for v in (line.blueprint_id, line.print_provider_id, line.variant_id)):
                raise CheckFailed('Verify the Printify catalog IDs before sending.')
            variants.setdefault((line.blueprint_id, line.print_provider_id), set()).add(line.variant_id)
    for (blueprint, printer), required in variants.items():
        rows = read(f'catalog/blueprints/{blueprint}/print_providers/{printer}/variants.json',
                    params={'show-out-of-stock': 0}, client=http)
        if not required.issubset({str(v['id']) for v in rows['variants']}):
            raise CheckFailed('A mapped Printify variant is unavailable at its print provider.')


def merchize_check(ref, http):
    from .merchize import Merchize
    from .providers import ProviderError
    try:
        Merchize(http).check_unused(ref)
    except ProviderError as exc:
        raise CheckFailed('Merchize could not confirm there is no previous order for this reference.') from exc


def reconcile_sources(order, providers, http):
    if settings.order_source == 'airtable':
        upstream = ('Airtable', lambda: airtable_check(order, http))
    elif settings.order_source == 'shopify':
        upstream = ('Shopify', lambda: shopify_check(order, http))
    else:
        return [('Order source', 'Unrecognized order source. Check the configuration.')]
    reads = [upstream, ('Teeinblue', lambda: teeinblue_check(order, http))]
    for provider in providers:
        if provider == 'printify':
            reads.append(('Printify', lambda: printify_order_check(order, http)))
            continue
        lookup = {'dreamship': dreamship_check, 'printway': printway_check, 'merchize': merchize_check}[provider]
        reads.append((provider.capitalize(), lambda fn=lookup: fn(order.dispatch_reference, http)))
    results = []
    for source, read in reads:
        try:
            read()
        except CheckFailed as exc:
            results.append((source, str(exc)))
        except Exception:
            # Vendor/OAuth exceptions may contain customer data or API response bodies.
            results.append((source, f"{source} lookup unavailable. Check the connection and retry."))
        else:
            results.append((source, ''))
    return results
