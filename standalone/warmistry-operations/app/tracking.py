"""Display USPS tracking from saved supplier shipment records."""
import re
from urllib.parse import parse_qs, urlsplit

from .ingestion import obj, safe_http_url


def _label(value):
    compact = re.sub(r'[\s-]', '', str(value or ''))
    if re.fullmatch(r'(?:[0-9]{8,34}|[A-Za-z]{2}[0-9]{9}[A-Za-z]{2})', compact):
        return compact.upper()
    return ''


def usps_label(shipment):
    """Return None for other carriers, or an empty string for USPS without a usable label."""
    carrier = re.sub(r'[^a-z0-9]+', ' ', str(shipment.get('carrier') or '').lower()).strip()
    named_usps = re.match(r'^(?:usps|u s p s|us postal service|united states postal service)\b', carrier)
    if carrier and not named_usps:
        return None

    try:
        url = urlsplit(shipment.get('url') or '')
        official = url.scheme in ('http', 'https') and url.hostname in {
            'tools.usps.com', 'www.usps.com', 'usps.com',
        }
    except ValueError:
        official = False
    if not named_usps and not official:
        return None
    if shipment.get('number'):
        return _label(shipment['number'])
    if official:
        parts = url.path.strip('/').split('/')
        if len(parts) == 2 and parts[0].lower() == 'tracking':
            return _label(parts[1])
        labels = [v for k, values in parse_qs(url.query).items()
                  if k.lower() in ('tlabels', 'qtc_tlabels1', 'tracknums')
                  for v in values]
        if len(labels) == 1:
            return _label(labels[0])
    return ''


def drawer_shipments(order):
    """Group observations of the same parcel across items and fulfillment sources."""
    parcels = {}

    def add(shipment, source, test=False):
        if not isinstance(shipment, dict):
            return
        carrier = str(shipment.get('carrier') or '').strip()
        number = str(shipment.get('number') or '').strip()
        url = safe_http_url(shipment.get('url'))
        label = usps_label(shipment)
        if label is not None:
            carrier, number = 'USPS', label or number
        if not number and not url:
            return
        key = (test, carrier.casefold(), number.upper()) if number else (test, url)
        parcel = parcels.setdefault(key, dict(carrier=carrier, number=number, url=url,
                                               status='', sources=[], test=test))
        if not parcel['url']:
            parcel['url'] = url
        if not parcel['status']:
            parcel['status'] = shipment.get('status') or ''
        if source not in parcel['sources']:
            parcel['sources'].append(source)

    for job in order.jobs:
        test = bool(obj(job.submitted_snapshot, {}).get('test_order'))
        for shipment in obj(job.tracking_json, []):
            add(shipment, job.provider.capitalize(), test)
    evidence = order.teeinblue_fulfillment
    if evidence:
        for line in obj(evidence.lines_json, {}).values():
            provider = line.get('provider') or ''
            source = 'Teeinblue' + (' · ' + provider.capitalize() if provider else '')
            for shipment in (line.get('tracking') or {}).values():
                add(shipment, 'Dreamship' if shipment.get('source') == 'Dreamship' else source)
    return list(parcels.values())
