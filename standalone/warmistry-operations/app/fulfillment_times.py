"""Event times supplied by an identified source. A carrier label or poll time is not a scan."""
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .models import FulfillmentTime

UTC = timezone.utc
EVENT_KEYS = {
    'accepted': ('accepted_at', 'provider_accepted_at'),
    'handoff': ('carrier_accepted_at', 'picked_up_at', 'first_carrier_scan_at'),
    'delivered': ('delivered_at',),
}


def instant(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    return None


def db_time(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def event_times(row):
    if not isinstance(row, dict):
        return {}
    found = {}
    for kind, keys in EVENT_KEYS.items():
        moments = [t for key in keys if (t := instant(row.get(key))) and t <= datetime.now(UTC)]
        if moments:
            found[kind] = min(moments)
    return found


def acceptance(row):
    at = event_times(row).get('accepted')
    return {'accepted_at': at.isoformat()} if at else {}


def deadline(day, zone):
    try:
        if not isinstance(day, str) or len(day) != 10 or not zone or len(zone) > 80:
            raise ValueError
        local = ZoneInfo(zone)
        return datetime.combine(date.fromisoformat(day), time.max, local).astimezone(UTC)
    except (ValueError, TypeError, OverflowError, ZoneInfoNotFoundError):
        raise ValueError('Enter a calendar date and its IANA time zone (e.g. America/Los_Angeles).') from None


def record(db, order_id, provider, parcel, kind, at, source, zone='UTC'):
    """Atomic across imports, tracking jobs and operators. Original deadlines are write-once."""
    insert = pg_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
    stmt = insert(FulfillmentTime).values(order_id=order_id, provider=provider, parcel=parcel,
                                          kind=kind, at=at, source=source[:180], zone=zone)
    keys = ['order_id', 'provider', 'parcel', 'kind']
    if kind.endswith('_due'):
        stmt = stmt.on_conflict_do_nothing(index_elements=keys)
    else:
        stmt = stmt.on_conflict_do_update(index_elements=keys, set_={'at': at, 'source': source[:180], 'zone': zone},
                                           where=FulfillmentTime.at > at)
    return db.execute(stmt).rowcount > 0


def capture(db, oid, provider, row, parcel='', source='provider'):
    for kind, at in event_times(row).items():
        if (kind == 'accepted' and not parcel) or (kind != 'accepted' and parcel):
            record(db, oid, provider, parcel.strip().upper()[:180], kind, at, source)


def import_promise(db, oid, raw, source):
    attrs = {a.get('key') or a.get('name'): a.get('value') for a in
             (raw.get('customAttributes') or raw.get('note_attributes') or []) if isinstance(a, dict)}
    day = raw.get('promised_delivery_date') or attrs.get('promised_delivery_date')
    zone = raw.get('delivery_timezone') or attrs.get('delivery_timezone')
    if day and isinstance(zone, str):
        try:
            at = deadline(day, zone)
        except ValueError:
            return
        record(db, oid, '', '', 'delivery_due', at, source, zone)


def service_evidence(row):
    value = row.get('shipping_service') or row.get('shipping_method') or row.get('service_level')
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        label = str(value).strip().lower()
        if label and len(label) <= 100:
            return {'shipping_service': label}
    return {}


def record_service(db, oid, provider, service, source):
    from .models import FulfillmentRoute
    data = service_evidence({'shipping_service':service})
    if not data:
        return False
    insert = pg_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
    statement = insert(FulfillmentRoute).values(order_id=oid,provider=provider,
                                      service=data['shipping_service'],source=source[:180])
    return db.execute(statement.on_conflict_do_nothing(index_elements=['order_id','provider'])).rowcount > 0
