"""Teeinblue Seller API: strict ID match, no PII and no supplier writes."""
import os
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, SimpleTestCase
from django.urls import reverse

from routing.teeinblue_seller import (
    fetch_order_detail, search_orders_by_display_name, TeeinblueReadError,
)
from routing.teeinblue_reconciliation import (
    normalize_order, preview_teeinblue_order,
    save_verified_evidence, TeeinblueReconcileError,
)
from routing.models import (
    TeeinblueOrderReconciliation, TeeinblueReconciliationEvent,
    TeeinblueProviderAssignment, PilotDispatchIntent, ProviderDispatchAttempt,
)
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging
from pod.models import FulfillmentOrder

BASE = "https://api.teeinblue.com/openapi/v1/orders"
ORDER = {
    "id": 54555012, "order_name": "#WIT1236",
    "platform_order_id": "987654321", "platform_domain": "demo.myshopify.com",
    "financial_status": "paid", "fulfillment_status": "unfulfilled",
    "status": "customized", "email": "SECRET@EXAMPLE.COM",
    "shipping_address": {"name": "PRIVATE PERSON", "street": "PRIVATE STREET"},
    "line_items": [{"id": 7, "sku": "16301", "quantity": 1,
                    "design_url": "https://secret.example/PRIVATE-ARTWORK.png",
                    "customizations": [{"note": "PRIVATE CUSTOMIZATION"}]}],
}


def reply(data, status=200):
    return Mock(status_code=status, ok=200 <= status < 300,
                json=Mock(return_value=data))


class SellerReadClientTests(SimpleTestCase):
    @patch.dict(os.environ, {
        "TEEINBLUE_API_KEY": "FAKE-SECRET",
        "TEEINBLUE_ORDER_GET_URL_TEMPLATE": BASE + "/{order_id}",
    })
    @patch("routing.teeinblue_seller.requests.get")
    def test_detail_only_numeric_get_and_list_exact(self, get):
        get.return_value = reply(ORDER)
        self.assertEqual(fetch_order_detail("54555012")["id"], 54555012)
        self.assertEqual(get.call_args.args[0], BASE + "/54555012")
        self.assertEqual(get.call_args.kwargs["params"], {"include_customization": "true"})
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer FAKE-SECRET")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        with self.assertRaises(TeeinblueReadError):
            fetch_order_detail("WIT1236")
        self.assertEqual(get.call_count, 1)
        get.return_value = reply({"data": [
            ORDER, {"id": 3, "order_name": "#WIT12361", "platform_order_id": "2"},
        ]})
        result = search_orders_by_display_name("#WIT1236")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["id"], "54555012")
        self.assertNotIn("SECRET", str(result))
        self.assertEqual(get.call_args.kwargs["params"], {"s": "#WIT1236"})

    @patch.dict(os.environ, {
        "TEEINBLUE_API_KEY": "FAKE-SECRET",
        "TEEINBLUE_ORDER_GET_URL_TEMPLATE": "https://evil.example/orders/{order_id}",
    })
    @patch("routing.teeinblue_seller.requests.get")
    def test_only_allowlisted_origin(self, get):
        with self.assertRaises(TeeinblueReadError):
            fetch_order_detail("54555012")
        get.assert_not_called()

    @patch.dict(os.environ, {
        "TEEINBLUE_API_KEY": "FAKE-SECRET",
        "TEEINBLUE_ORDER_GET_URL_TEMPLATE": BASE + "/{order_id}",
    })
    @patch("routing.teeinblue_seller.requests.get")
    def test_http_errors_redacted(self, get):
        for code in (302, 401, 403, 404, 429, 500):
            get.return_value = reply({"token": "FAKE-SECRET"}, code)
            with self.assertRaises(TeeinblueReadError) as raised:
                fetch_order_detail("54555012")
            self.assertNotIn("FAKE-SECRET", str(raised.exception))

    def test_safe_whitelist_and_no_inferred_printer(self):
        normalized = normalize_order(ORDER)
        self.assertEqual(normalized["platform_order_id"], "987654321")
        self.assertEqual(normalized["item_count"], 1)
        self.assertTrue(normalized["design_structure_present"])
        self.assertFalse(normalized["provider_assignment_verified"])
        for sensitive in ("SECRET@", "PRIVATE", "https://secret", "CUSTOMIZATION"):
            self.assertNotIn(sensitive, str(normalized))
        self.assertEqual(normalize_order({"data": ORDER})["evidence_fingerprint"],
                         normalized["evidence_fingerprint"])


class SellerReconciliationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "teeinblue-staff", password="TEST_ONLY", is_staff=True,
        )
        cls.guest = get_user_model().objects.create_user(
            "teeinblue-guest", password="TEST_ONLY",
        )
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/987654321",
            order_name="#WIT1236", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/98765",
            product_title="Test Glass", fulfilled_sku="16301",
            variant_title="Glass / 3x3", quantity=1,
        )

    def test_preview_safe_save_idempotent_and_no_dispatch(self):
        with patch("routing.teeinblue_reconciliation.fetch_order_detail", return_value=ORDER):
            result = preview_teeinblue_order(
                order=self.order, teeinblue_id="54555012",
                shop_name="demo.myshopify.com",
            )
            self.assertFalse(result["saved"])
            self.assertFalse(TeeinblueOrderReconciliation.objects.exists())
            saved = preview_teeinblue_order(
                order=self.order, teeinblue_id="54555012", persist=True,
                actor=self.staff, shop_name="demo.myshopify.com",
            )
            again = preview_teeinblue_order(
                order=self.order, teeinblue_id="54555012", persist=True,
                actor=self.staff, shop_name="demo.myshopify.com",
            )
        self.assertTrue(saved["changed"])
        self.assertFalse(again["changed"])
        self.assertEqual(TeeinblueOrderReconciliation.objects.count(), 1)
        self.assertEqual(TeeinblueReconciliationEvent.objects.count(), 1)
        self.assertFalse(TeeinblueProviderAssignment.objects.exists())
        self.assertFalse(PilotDispatchIntent.objects.exists())
        self.assertFalse(ProviderDispatchAttempt.objects.exists())
        self.assertFalse(FulfillmentOrder.objects.exists())

    def test_changed_fulfillment_only_updates_safe_metadata(self):
        save_verified_evidence(
            order_id=self.order.pk, normalized=normalize_order(ORDER),
            actor=self.staff, shop_name="demo.myshopify.com",
        )
        updated = dict(ORDER, fulfillment_status="fulfilled")
        rec, changed = save_verified_evidence(
            order_id=self.order.pk, normalized=normalize_order(updated),
            actor=self.staff, shop_name="demo.myshopify.com",
        )
        self.assertTrue(changed)
        self.assertEqual(rec.fulfillment_status, "fulfilled")
        self.assertEqual(TeeinblueReconciliationEvent.objects.count(), 2)

    def test_wrong_id_name_platform_or_shop_rejected(self):
        cases = [
            dict(ORDER, id=999),
            dict(ORDER, platform_order_id="12345"),
            dict(ORDER, order_name="#OTHER"),
            dict(ORDER, platform_domain="wrong.myshopify.com"),
        ]
        for data in cases:
            with self.subTest(data=data):
                with patch("routing.teeinblue_reconciliation.fetch_order_detail", return_value=data):
                    with self.assertRaises(TeeinblueReconcileError):
                        preview_teeinblue_order(
                            order=self.order, teeinblue_id="54555012",
                            actor=self.staff, persist=True,
                            shop_name="demo.myshopify.com",
                        )
        self.assertFalse(TeeinblueOrderReconciliation.objects.exists())

    def test_unprivileged_cannot_save(self):
        with self.assertRaises(TeeinblueReconcileError):
            save_verified_evidence(
                order_id=self.order.pk, normalized=normalize_order(ORDER),
                actor=self.guest, shop_name="demo.myshopify.com",
            )

    @patch.dict(os.environ, {"SHOPIFY_SHOP": "demo.myshopify.com"})
    def test_staff_web_ui_no_get_network_and_csrf(self):
        # Real developers have different SHOPIFY_SHOP in their .env.
        # Keep the fixture shop deterministic without disabling the
        # runtime's important cross-store validation.
        url = reverse("routing:teeinblue_reconcile", args=[self.order.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.get") as get, patch("requests.post") as post:
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200)
            get.assert_not_called()
            post.assert_not_called()
        with patch("routing.views.preview_teeinblue_order") as preview:
            no_checkbox = self.client.post(url, {
                "action": "save", "teeinblue_id": "54555012",
            })
            preview.assert_not_called()
            self.assertContains(no_checkbox, "Phải xác nhận")
        with patch("routing.teeinblue_reconciliation.fetch_order_detail", return_value=ORDER):
            saved = self.client.post(url, {
                "action": "save", "teeinblue_id": "54555012",
                "explicit_save": "yes",
            })
            self.assertEqual(saved.status_code, 200)
        self.assertNotContains(saved, "SECRET@EXAMPLE")
        self.assertNotContains(saved, "PRIVATE PERSON")
        self.assertEqual(TeeinblueOrderReconciliation.objects.count(), 1)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(url, {"action": "search"}).status_code, 403)

    @patch.dict(os.environ, {"SHOPIFY_SHOP": "different-store.myshopify.com"})
    def test_staff_web_ui_rejects_cross_store_evidence(self):
        # A real SHOPIFY_SHOP mismatch must still fail closed, even if
        # the synthetic order ID, display name and token otherwise match.
        self.client.force_login(self.staff)
        url = reverse("routing:teeinblue_reconcile", args=[self.order.pk])
        with patch("routing.teeinblue_reconciliation.fetch_order_detail", return_value=ORDER):
            res = self.client.post(url, {
                "action": "save", "teeinblue_id": "54555012",
                "explicit_save": "yes",
            })
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Đơn thuộc shop khác Shopify đang cấu hình")
        self.assertFalse(TeeinblueOrderReconciliation.objects.exists())
        self.assertFalse(TeeinblueReconciliationEvent.objects.exists())

    def test_search_filters_by_shopify_id_and_link_visible(self):
        self.client.force_login(self.staff)
        url = reverse("routing:teeinblue_reconcile", args=[self.order.pk])
        with patch("routing.views.search_orders_by_display_name") as search:
            search.return_value = [
                {"id": "54555012", "order_name": "#WIT1236", "platform_order_id": "987654321"},
                {"id": "54555013", "order_name": "#WIT1236", "platform_order_id": "999999"},
            ]
            page = self.client.post(url, {"action": "search"})
            self.assertContains(page, "54555012")
            self.assertNotContains(page, "54555013")
        stage = self.client.get(reverse("routing:staging_review", args=[self.order.pk]))
        self.assertContains(stage, url)


    def test_teeinblue_fulfilled_blocks_pilot_even_if_shopify_unfulfilled(self):
        from routing.pilot_control import assess_pilot_gates, request_pilot_review, PilotGateError
        from routing.production_readiness import build_production_readiness
        from routing.staging_routing import record_teeinblue_assigned_provider, save_staging_routing_draft
        normalized = normalize_order(dict(ORDER, fulfillment_status="fulfilled"))
        save_verified_evidence(
            order_id=self.order.pk, normalized=normalized,
            actor=self.staff, shop_name="demo.myshopify.com",
        )
        record_teeinblue_assigned_provider(
            line_id=self.line.pk, provider_code="PRINTIFY",
            source_reference="PRODUCT-BASE-16301",
            actor=self.staff, confirmed=True,
        )
        save_staging_routing_draft(
            line_id=self.line.pk, mode="ORIGINAL", selected_provider="",
            reason="", actor=self.staff, confirmed=True,
        )
        gate = assess_pilot_gates(self.line)
        self.assertTrue(gate["hard_blocked"])
        self.assertFalse(gate["can_send"])
        self.assertTrue(any("Teeinblue Seller API" in item for item in gate["issues"]))
        with self.assertRaises(PilotGateError):
            request_pilot_review(
                line_id=self.line.pk, actor=self.staff,
                rationale="Kiểm tra trạng thái nhưng không gửi đơn",
                confirmed=True,
            )
        readiness = build_production_readiness(self.order)
        self.assertTrue(readiness["teeinblue_reconciled"])
        self.assertEqual(readiness["teeinblue_seller_fulfillment"], "fulfilled")
        self.assertIn("TEEINBLUE_FULFILLED", [x["code"] for x in readiness["blockers"]])
        self.assertFalse(PilotDispatchIntent.objects.exists())
