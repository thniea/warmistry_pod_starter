"""Customer spending uses net payments when available, then confirmed sales."""
from decimal import Decimal, InvalidOperation

from sqlalchemy import case
from .models import Activity, CustomerOrderPayment, Order, OrderSales


def capture_payment(db, order, raw, source, previous):
    if order.payment == 'PAID' and previous != 'PAID':
        # Timestamp is when the payment was observed, not when the card was charged.
        db.add(Activity(order_id=order.id, actor=source, event='payment_observed',
                        detail='The order source marked the order as paid.'))
    money = (raw.get('netPaymentSet') or {}).get('shopMoney') or {}
    if source == 'airtable':
        if order.payment not in ('PAID', 'PARTIALLY_REFUNDED'):
            return
        try:
            total, refunded = (Decimal(str(raw.get(key))) for key in ('sales_amount','sales_refunded'))
            if not (total.is_finite() and refunded.is_finite() and 0 <= refunded <= total < 10**18):
                return
        except InvalidOperation:
            return
        money = {'amount': total - refunded, 'currencyCode': order.currency}
    elif source != 'shopify' or not ('netPaymentSet' in raw or 'test' in raw):
        return
    record = db.get(CustomerOrderPayment, order.id)
    if record is None:
        record = CustomerOrderPayment(order_id=order.id)
        db.add(record)
    if isinstance(raw.get('test'), bool):
        record.test = raw['test']
    try:
        net = Decimal(str(money.get('amount')))
    except InvalidOperation:
        return
    if net.is_finite() and abs(net) < 10**18 and money.get('currencyCode') == order.currency:
        record.net, record.currency, record.source_updated = net, order.currency, order.source_updated


def spend_expression():
    known_net = (CustomerOrderPayment.net.is_not(None) & (CustomerOrderPayment.currency == Order.currency)
                 & (CustomerOrderPayment.source_updated >= Order.source_updated))
    return case((CustomerOrderPayment.test.is_(True), None),
                (Order.payment.in_(('REFUNDED','VOIDED')), None),
                (known_net & (CustomerOrderPayment.net != 0), CustomerOrderPayment.net),
                (known_net, None),
                ((Order.payment == 'PAID') & ~Order.cancelled & (OrderSales.sold_items != '[]'), OrderSales.amount))
