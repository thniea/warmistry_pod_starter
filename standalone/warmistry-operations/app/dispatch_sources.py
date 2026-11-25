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
    if not settings.teeinblue_api_key or not tib._order_number(order):
        raise CheckFailed("Teeinblue order lookup is unavailable.")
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
        rows = result.get('results')
        if not isinstance(rows, list) or type(result.get('count')) is not int:
            raise CheckFailed("Dreamship returned an unverified search result.")
        if any(str(row.get('reference_id', '')).lstrip('#') == ref.lstrip('#') for row in rows):
            raise CheckFailed("An order with this reference already exists at Dreamship.")
        if rows or result['count'] != 0 or result.get('next'):
            raise CheckFailed("Dreamship did not confirm an empty search for this reference.")


def printway_check(ref, http):
    # Inspect returned merchant references across complete pages; a search term
    # alone cannot prove absence across differently prefixed order names.
    supplier = Printway(http)
    key = ref.lstrip('#')
    detail_path = supplier.configured_path('PRINTWAY_DETAIL_PATH')
    if '{id}' not in detail_path:
        absent = True
        for reference in dict.fromkeys((ref, key)):
            response = http.request('GET', supplier.base + detail_path, headers=supplier.headers(),
                                    json={'order_name': reference})
            if response.status_code not in (200, 400, 404):
                response.raise_for_status()
            try:
                body = response.json()
            except ValueError:
                body = {}
            if not isinstance(body, dict):
                body = {}
            detail = supplier.order_data(body)
            if detail.get('pw_order_id') and str(detail.get('order_name', '')).lstrip('#').casefold() == key.casefold():
                raise CheckFailed("An order with this reference already exists at Printway.")
            # An endpoint-level 404, empty data or unsuccessful generic response
            # does not establish absence. Fall back to the paginated order list.
            message = str(body.get('message') or '').strip().casefold().rstrip('.')
            if body.get('success') is not False or message not in ('order not found', 'order does not exist'):
                absent = False
                break
        if absent:
            return
    seen = set()
    total = None
    for page in range(1, 21):
        result = supplier._request('GET', supplier.base + '/order/list', headers=supplier.headers(),
                                   params={'page': page, 'limit': 100})
        rows = result.get('data')
        pages = result.get('totalPage')
        if (result.get('success') is not True or not isinstance(rows, list) or
                type(pages) is not int or pages < 0 or result.get('page') != page or
                (total is not None and total != pages)):
            break
        total = pages
        for row in rows:
            if not isinstance(row, dict) or not row.get('order_name') or not row.get('pw_order_id'):
                raise CheckFailed("Printway returned an incomplete order record.")
            if str(row['order_name']).strip().lstrip('#').casefold() == key.casefold():
                raise CheckFailed("An order with this reference already exists at Printway.")
            if row['pw_order_id'] in seen:
                raise CheckFailed("Printway pagination changed. Run the check again.")
            seen.add(row['pw_order_id'])
        if not rows and page < pages:
            break
        if page >= pages:
            return
    raise CheckFailed("Printway did not confirm a complete order search.")


def reconcile_sources(order, providers, http):
    if settings.order_source == 'airtable':
        upstream = ('Airtable', lambda: airtable_check(order, http))
    elif settings.order_source == 'shopify':
        upstream = ('Shopify', lambda: shopify_check(order, http))
    else:
        return [('Order source', 'Unrecognized order source. Check the configuration.')]
    reads = [upstream, ('Teeinblue', lambda: teeinblue_check(order, http))]
    for provider in providers:
        lookup = {'dreamship': dreamship_check, 'printway': printway_check}[provider]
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
