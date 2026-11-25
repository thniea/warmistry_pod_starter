"""Display-only contact masking for free-form order and customer fields."""
import json
import re

from jinja2 import pass_context


_EMAIL = re.compile(r"[^\s<>()\[\],;:@]+@[^\s<>()\[\],;:@]+\.[^\W\d_]+", re.UNICODE)
_PHONE = re.compile(r'(?<![\w])\+?\d?(?:[ ().-]*\d){10,15}(?![\w])')
_LOCAL_PHONE = re.compile(r'(?<![\w])(?:\d{3}[-. ]\d{4})(?![\w])')
_CONTACT_FIELD = re.compile(r'(?:e[ -]?mail|phone|telephone|mobile|address|postal|zip.?code|địa chỉ|điện thoại)', re.I)


def _contact_tokens(ctx):
    """Use only the already-loaded customer and order records in this page."""
    customer, order = ctx.get('customer'), ctx.get('order')
    tokens = set()
    if customer is not None:
        tokens.update([getattr(customer, 'email', ''), getattr(customer, 'phone', '')])
    if order is not None:
        tokens.add(getattr(order, 'customer_email', ''))
    for raw in (getattr(customer, 'address_json', ''), getattr(order, 'shipping_json', '')):
        try:
            address = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            continue
        if isinstance(address, dict):
            tokens.update(address.get(k) for k in ('address1', 'address2', 'phone', 'order_contact_phone')
                          if isinstance(address.get(k), str))
    for address in ctx.get('addresses') or ():
        # CRM groups historical addresses as street lines, city/region/ZIP and country.
        lines = address.get('lines') or []
        tokens.update(line for line in lines[:-2] if isinstance(line, str))
    return tuple(sorted((s for s in tokens if s and len(s.strip()) >= 5), key=len, reverse=True))


@pass_context
def contact_text(ctx, value, field=''):
    """Preserve display text for authorized readers and mask contact-like values elsewhere."""
    if value is None:
        return ''
    can = ctx.get('can')
    if can and can('customer_contact'):
        return value
    if field and _CONTACT_FIELD.search(str(field)):
        return 'Contact information hidden'
    text = _LOCAL_PHONE.sub('Phone hidden', _PHONE.sub('Phone hidden', _EMAIL.sub('Email hidden', str(value))))
    for token in _contact_tokens(ctx):
        if token.casefold() in text.casefold():
            text = re.sub(re.escape(token), 'Contact information hidden', text, flags=re.I)
    return text
