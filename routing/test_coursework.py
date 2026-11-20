import base64
import hashlib
import hmac
import json
import os
import smtplib
from io import BytesIO
from unittest.mock import patch

from PIL import Image
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from pod.models import CustomerOrder, EmailLog, OrderItem, OrderItemDesign, ProductCategory, ShipmentTracking, Workshop
from shopify_staging.models import ShopifyLineStaging, ShopifyOrderStaging
from .coursework import GROUP_PREFIX, WORKSHOPS, choices, dispatch, review
from .coursework_email import notify
from .demo_intake import fixture_status, import_fixture
from .services import RoutingError, simulate_dispatch_order


class CourseworkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_coursework", verbosity=0)
        cls.staff = get_user_model().objects.create_user("uat-staff", password="local-test-password", is_staff=True)
        cls.a = get_user_model().objects.create_user("uat-a", password="local-test-password")
        cls.b = get_user_model().objects.create_user("uat-b")
        for user, code in zip((cls.a, cls.b), WORKSHOPS):
            user.groups.add(Group.objects.create(name=GROUP_PREFIX + code))

    def test_imported_shopify_order_is_visible_to_staff_for_review(self):
        gid = "gid://shopify/Order/1001"
        line_gid = "gid://shopify/LineItem/11"
        staging = ShopifyOrderStaging.objects.create(shopify_order_gid=gid, order_name="#1001")
        ShopifyLineStaging.objects.create(
            order=staging, shopify_line_gid=line_gid, product_title="Cốc cá nhân hóa",
            quantity=1, shopify_sku="war_demo", fulfilled_sku="5257", variant_title="White / 11oz",
        )
        order = CustomerOrder.objects.create(
            order_number="#1001", shopify_order_gid=gid, customer_name="Demo",
            customer_email="demo@example.invalid", shipping_address="Địa chỉ thử nghiệm",
            total_amount=25, order_status="Imported_Review",
        )
        item = OrderItem.objects.create(
            order=order, shopify_line_item_gid=line_gid, product_name="Cốc cá nhân hóa",
            category=ProductCategory.objects.first(), quantity=1, unit_price=25,
        )
        OrderItemDesign.objects.create(item=item, file_url="https://example.invalid/print.png")
        detail = reverse("routing:coursework_imported", args=[order.pk])
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("routing:coursework")), detail)
        self.assertContains(self.client.get(detail), "5257")
        self.assertContains(self.client.get(detail), "Chờ duyệt file")
        self.assertEqual(self.client.post(detail).status_code, 405)
        self.client.force_login(self.a)
        self.assertEqual(self.client.get(detail).status_code, 403)

    def stage_ready(self):
        call_command("seed_coursework", ready=True, verbosity=0)
        return ShopifyOrderStaging.objects.get(order_name="UAT-001")

    def import_ready(self):
        return import_fixture(self.stage_ready())

    def approve(self, order):
        for item in order.items.all():
            review(order.pk, item.pk, "approve_file", self.staff)
            mapping = choices(item).get(is_default=True)
            review(order.pk, item.pk, "approve_workshop", self.staff, mapping.pk)

    def test_waiting_dry_run_replay_and_dashboard(self):
        staging = ShopifyOrderStaging.objects.get(order_name="UAT-001")
        self.assertEqual(fixture_status(staging), "WAITING_DESIGN")
        with self.assertRaisesMessage(RoutingError, "WAITING_DESIGN"):
            import_fixture(staging)
        self.client.force_login(self.staff)
        url = reverse("routing:coursework")
        self.assertContains(self.client.get(url), "WAITING_DESIGN")
        self.assertNotContains(self.client.get(url + "?q=absent"), "UAT-001")
        self.assertFalse(CustomerOrder.objects.exists())
        self.client.post(url, {"action": "refresh"})
        self.assertContains(self.client.get(url), "READY")
        for _ in range(2):
            self.client.post(url, {"action": "import", "stage_id": staging.pk})
        self.assertEqual(CustomerOrder.objects.get().items.count(), 3)
        call_command("seed_coursework", verbosity=0)
        self.assertEqual(fixture_status(staging), "READY")

    def test_file_mismatch_and_no_eligible_workshop(self):
        order = self.import_ready()
        item = order.items.first()
        item.design.file_url = "/fixture-artwork/12.png"
        item.design.save(update_fields=["file_url"])
        with self.assertRaises(RoutingError):
            review(order.pk, item.pk, "approve_file", self.staff)
        item.design.file_url = "/fixture-artwork/11.png"
        item.design.save(update_fields=["file_url"])
        review(order.pk, item.pk, "approve_file", self.staff)
        Workshop.objects.filter(code__in=(WORKSHOPS[0], WORKSHOPS[2])).update(active=False)
        self.assertFalse(choices(item).exists())

    def test_paused_fallback_and_reason(self):
        order = self.import_ready()
        item = order.items.first()
        review(order.pk, item.pk, "approve_file", self.staff)
        default = choices(item).get(is_default=True)
        alternative = choices(item).get(is_default=False)
        review(order.pk, item.pk, "approve_workshop", self.staff, default.pk)
        Workshop.objects.filter(pk=default.provider_id).update(active=False)
        self.assertEqual(list(choices(item)), [alternative])
        with self.assertRaisesMessage(RoutingError, "Nhập lý do"):
            review(order.pk, item.pk, "approve_workshop", self.staff, alternative.pk)
        review(order.pk, item.pk, "approve_workshop", self.staff, alternative.pk, "Xưởng A tạm dừng")
        self.assertIn("Xưởng A tạm dừng", item.provider_route.events.first().description)

    def test_unknown_sku_and_unpaid(self):
        staging = self.stage_ready()
        staging.lines.filter(shopify_sku="UAT-MUG").update(shopify_sku="UNMAPPED")
        self.assertEqual(fixture_status(staging), "SKU_NOT_MAPPED")
        staging.financial_status = "PENDING"
        self.assertEqual(fixture_status(staging), "PAYMENT_REQUIRED")

    def test_full_http_workflow_and_isolation(self):
        order = self.import_ready()
        self.approve(order)
        self.client.force_login(self.staff)
        order_url = reverse("routing:coursework_order", args=[order.pk])
        self.assertContains(self.client.get(order_url), "Xác nhận đúng file")
        with self.assertRaises(RoutingError):
            simulate_dispatch_order(order.pk, {}, self.staff)
        self.client.post(order_url, {"action": "dispatch"})
        with self.assertRaises(RoutingError):
            dispatch(order.pk, self.staff)
        a, b = order.fulfillments.order_by("workshop__code")
        self.assertEqual([a.lines.count(), b.lines.count()], [2, 1])
        self.assertEqual(order.provider_attempts.count(), 2)
        with self.assertRaisesMessage(RoutingError, "đã gửi"):
            review(order.pk, order.items.first().pk, "approve_workshop", self.staff)
        self.client.logout()
        self.assertTrue(self.client.login(username="uat-a", password="local-test-password"))
        url_a = reverse("routing:coursework_workshop_order", args=[a.pk])
        url_b = reverse("routing:coursework_workshop_order", args=[b.pk])
        inbox = reverse("routing:coursework_workshop")
        self.assertContains(self.client.get(inbox), a.code)
        self.assertNotContains(self.client.get(inbox), b.code)
        self.assertEqual(self.client.get(url_b).status_code, 404)
        self.assertEqual(self.client.post(url_b, {"action": "ACCEPT"}).status_code, 404)
        art = reverse("routing:coursework_artwork", args=[b.lines.get().item_id])
        self.assertEqual(self.client.get(art).status_code, 404)
        good = reverse("routing:coursework_artwork", args=[a.lines.first().item_id])
        png = self.client.get(good)
        self.assertEqual(Image.open(BytesIO(b"".join(png.streaming_content))).size, (600, 400))
        for url, user, track in ((url_a, self.a, "SIM-UAT-1001"), (url_b, self.b, "SIM-UAT-1002")):
            self.client.force_login(user)
            for action in ("ACCEPT", "PRODUCE", "COMPLETE"):
                self.client.post(url, {"action": action})
            self.client.post(url, {"action": "SHIP", "tracking": "bad"})
            self.assertFalse(ShipmentTracking.objects.filter(tracking_code="BAD").exists())
            with self.captureOnCommitCallbacks(execute=True), patch.dict(os.environ, {"WARMISTRY_DEMO_SMTP": "0"}):
                self.client.post(url, {"action": "SHIP", "tracking": track})
            self.client.post(url, {"action": "SHIP", "tracking": track})
        self.assertEqual(list(ShipmentTracking.objects.order_by("tracking_code").values_list("tracking_code", flat=True)),
                         ["SIM-UAT-1001", "SIM-UAT-1002"])
        self.assertEqual(list(EmailLog.objects.values_list("result", flat=True)), ["Simulated", "Simulated"])
        self.client.force_login(self.staff)
        self.client.post(order_url, {"action": "close"})
        order.refresh_from_db()
        self.assertEqual(order.order_status, "SIM_CLOSED")
        self.assertEqual(self.client.get(inbox).status_code, 403)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        self.assertEqual(csrf_client.post(order_url, {"action": "close"}).status_code, 403)

    @patch.dict(os.environ, {"WARMISTRY_DEMO_SMTP": "1", "WARMISTRY_DEMO_EMAIL": "uat@example.test",
        "WARMISTRY_DEMO_EMAIL_ALLOWLIST": "", "WARMISTRY_DEMO_SMTP_HOST": "smtp.example.test",
        "WARMISTRY_DEMO_SMTP_FROM": "sender@example.test", "WARMISTRY_DEMO_SMTP_USER": "local",
        "WARMISTRY_DEMO_SMTP_PASSWORD": "local-test-only"})
    @patch("routing.coursework_email.EmailBackend.send_messages")
    def test_smtp_blocked_failure_retry_and_no_duplicate(self, send):
        order = self.import_ready()
        self.approve(order)
        dispatch(order.pk, self.staff)
        fulfillment = order.fulfillments.first()
        ShipmentTracking.objects.create(fulfillment=fulfillment, tracking_code="SIM-UAT-1001")
        log = EmailLog.objects.create(order=order, fulfillment=fulfillment, result="Queued",
                                      subject="Demo tracking", recipient=order.customer_email)
        notify(log.pk)
        log.refresh_from_db()
        self.assertEqual(log.result, "Blocked")
        send.assert_not_called()
        with patch.dict(os.environ, {"WARMISTRY_DEMO_EMAIL_ALLOWLIST": "uat@example.test"}):
            send.side_effect = smtplib.SMTPAuthenticationError(535, b"invalid")
            notify(log.pk)
            log.refresh_from_db()
            self.assertEqual(log.result, "Failed")
            send.side_effect = None
            send.return_value = 1
            notify(log.pk)
            notify(log.pk)
        log.refresh_from_db()
        self.assertEqual((log.result, log.recipient, send.call_count), ("Sent", "uat@example.test", 2))

    @patch.dict(os.environ, {"WARMISTRY_DEV_SHOP": "demo.myshopify.com", "WARMISTRY_DEV_WEBHOOK_SECRET": "test-secret"})
    def test_hmac_webhook_test_only_and_replay(self):
        payload = {
            "test": True, "admin_graphql_api_id": "gid://shopify/Order/10", "name": "#1001",
            "financial_status": "paid", "email": "private@example.test",
            "line_items": [{"admin_graphql_api_id": "gid://shopify/LineItem/20",
                            "sku": "UAT-TEE", "quantity": 1, "title": "Demo", "properties": []}],
        }
        body = json.dumps(payload).encode()
        signed = base64.b64encode(hmac.digest(b"test-secret", body, hashlib.sha256)).decode()
        headers = {"X-Shopify-Hmac-SHA256": "wrong", "X-Shopify-Shop-Domain": "demo.myshopify.com",
                   "X-Shopify-Topic": "orders/create", "X-Shopify-Event-Id": "evt-test"}
        url = reverse("routing:coursework_webhook")
        self.assertEqual(self.client.post(url, body, content_type="application/json", headers=headers).status_code, 401)
        headers["X-Shopify-Hmac-SHA256"] = signed
        self.assertEqual(self.client.post(url, body, content_type="application/json", headers=headers).json()["status"], "staged")
        self.assertEqual(self.client.post(url, body, content_type="application/json", headers=headers).json()["status"], "duplicate")
        st = ShopifyOrderStaging.objects.get(order_name="#1001")
        self.assertEqual(st.lines.count(), 1)
        self.assertFalse(CustomerOrder.objects.exists())
        payload["test"] = False
        body = json.dumps(payload).encode()
        headers["X-Shopify-Hmac-SHA256"] = base64.b64encode(hmac.digest(b"test-secret", body, hashlib.sha256)).decode()
        self.assertEqual(self.client.post(url, body, content_type="application/json", headers=headers).json()["status"], "ignored")
