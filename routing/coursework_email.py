"""Optional SMTP notification to an explicitly allowlisted demo mailbox."""
import os
import smtplib

from django.core.mail import EmailMessage
from django.core.mail.backends.smtp import EmailBackend
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from pod.models import EmailLog
from django.utils import timezone


def notify(log_id):
    existing = EmailLog.objects.select_related("fulfillment__shipment").get(pk=log_id)
    if os.getenv("WARMISTRY_DEMO_SMTP", "") != "1":
        EmailLog.objects.filter(pk=log_id, result="Queued").update(result="Simulated")
        return
    recipient = os.getenv("WARMISTRY_DEMO_EMAIL", "").strip().lower()
    allowlist = {x.strip().lower() for x in os.getenv("WARMISTRY_DEMO_EMAIL_ALLOWLIST", "").split(",")}
    try:
        validate_email(recipient)
    except ValidationError:
        recipient = ""
    if not recipient or recipient not in allowlist:
        EmailLog.objects.filter(pk=log_id, result__in=("Queued", "Failed", "Blocked")).update(
            result="Blocked", error_message="Thiếu hộp thư demo trong allowlist.",
        )
        return
    host, sender = os.getenv("WARMISTRY_DEMO_SMTP_HOST", ""), os.getenv("WARMISTRY_DEMO_SMTP_FROM", "")
    username, password = os.getenv("WARMISTRY_DEMO_SMTP_USER", ""), os.getenv("WARMISTRY_DEMO_SMTP_PASSWORD", "")
    if not all((host, sender, username, password)):
        EmailLog.objects.filter(pk=log_id, result__in=("Queued", "Failed", "Blocked")).update(
            result="Failed", error_message="Thiếu cấu hình SMTP demo.",
        )
        return
    if not EmailLog.objects.filter(pk=log_id, result__in=("Queued", "Failed", "Blocked")).update(
        result="Sending", recipient=recipient, error_message="",
    ):
        return
    smtp = EmailBackend(host=host, port=587, username=username, password=password, use_tls=True, timeout=10)
    tracking = existing.fulfillment.shipment.tracking_code
    message = EmailMessage(
        subject=existing.subject,
        body=f"WARMISTRY · Thông báo thử nghiệm\nĐơn {existing.order.order_number}\n"
             f"Fulfillment {existing.fulfillment.code}\nTracking mô phỏng {tracking}\n",
        from_email=sender, to=[recipient], connection=smtp,
    )
    try:
        if message.send() != 1:
            raise RuntimeError("SMTP did not confirm message acceptance")
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused):
        EmailLog.objects.filter(pk=log_id).update(result="Failed", error_message="SMTP từ chối trước khi nhận email.")
    except (OSError, RuntimeError, ValueError):
        # A connection failure after DATA might mean the server received the message.
        EmailLog.objects.filter(pk=log_id).update(result="Uncertain", error_message="Kiểm tra hộp thư trước khi gửi lại.")
    else:
        EmailLog.objects.filter(pk=log_id).update(result="Sent", sent_at=timezone.now())
