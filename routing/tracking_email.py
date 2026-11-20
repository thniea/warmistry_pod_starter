import os
from smtplib import SMTPException

from django.core.exceptions import ValidationError
from django.core.mail import get_connection, send_mail
from django.core.validators import validate_email
from django.db.models import Exists, OuterRef

from shopify_staging.fulfillment_api import (
    ShopifyFulfillmentReadError, _graphql, _session_credentials,
)
from .models import PrintifyOrderObservation, PrintifyPilotSubmission, TrackingNotification


def send_tracking_notifications():
    if os.getenv("WARMISTRY_TRACKING_EMAIL_ENABLED") != "YES":
        return
    host = os.getenv("WARMISTRY_SMTP_HOST")
    sender = os.getenv("WARMISTRY_SMTP_FROM")
    if not host or not sender:
        return

    verified_submission = PrintifyPilotSubmission.objects.filter(
        shop_id=OuterRef("shop_id"),
        provider_order_id=OuterRef("provider_order_id"),
        intent__line__order_id=OuterRef("order_id"),
        state=PrintifyPilotSubmission.PRODUCTION_CONFIRMED,
    )
    pending = PrintifyOrderObservation.objects.filter(
        Exists(verified_submission),
        tracking_count__gt=0,
        trackingnotification__isnull=True,
        provider_status="fulfilled",
    ).select_related("order").order_by("pk")[:5]
    for observation in pending:
        _send_tracking_notification(observation, host, sender)


def _send_tracking_notification(observation, host, sender):
    gid = observation.order.shopify_order_gid
    shop, version, token = _session_credentials()
    result = _graphql(
        shop, version, token,
        "query Contact($id: ID!) { order(id: $id) { id email } }", gid,
    )
    order = (result.get("data") or {}).get("order") or {}
    recipient = order.get("email")
    if result.get("errors") or order.get("id") != gid or not recipient:
        raise ShopifyFulfillmentReadError("Không đọc được email của đơn Shopify.")
    try:
        validate_email(recipient)
    except ValidationError as exc:
        raise ShopifyFulfillmentReadError("Email của đơn không hợp lệ.") from exc

    tracking = "\n".join(
        f'{shipment["carrier"]}: {shipment["number"]}'
        for shipment in observation.shipments if shipment.get("number")
    )
    if not tracking:
        return
    notification, created = TrackingNotification.objects.get_or_create(observation=observation)
    if not created:
        return
    # An SMTP timeout can happen after acceptance. Never resend an uncertain delivery.
    try:
        connection = get_connection(
            backend="django.core.mail.backends.smtp.EmailBackend",
            host=host, port=int(os.getenv("WARMISTRY_SMTP_PORT", "587")),
            username=os.getenv("WARMISTRY_SMTP_USER", ""),
            password=os.getenv("WARMISTRY_SMTP_PASSWORD", ""),
            use_tls=True, use_ssl=False, timeout=20,
        )
        count = send_mail(
            "Warmistry | Cập nhật vận chuyển",
            f"Đơn {observation.order.order_name} đã được gửi.\n\n{tracking}",
            sender, [recipient], connection=connection,
        )
        notification.state = "SENT" if count == 1 else "REVIEW"
    except (SMTPException, OSError, ValueError):
        notification.state = "REVIEW"
    notification.save(update_fields=["state", "updated_at"])
