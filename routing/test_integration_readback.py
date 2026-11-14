"""Product Base diagnostics and actual Printify GET readback contracts."""
import json
import os
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from routing.models import (
    PrintifyOrderObservation, TeeinblueProviderAssignment,
    ProviderDispatchAttempt, PilotDispatchIntent,
)
from routing.product_base_diagnostics import inspect_payload
from routing.printify_order_observation import observe_printify_order
from routing.provider_api import ProviderProbeError
from routing.teeinblue_reconciliation import TeeinblueReconcileError
from routing.pilot_control import assess_pilot_gates, request_pilot_review, PilotGateError
from routing.production_readiness import build_production_readiness
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging
from pod.models import FulfillmentOrder

SELLER = {
    "id": 9001, "order_name": "#SYNTH-PB",
    "platform_order_id": "91001", "platform_domain": "demo.myshopify.com",
    "line_items": [
        {"id": 1, "product_base_id": 44, "print_provider": "PRIVATE-PROVIDER",
         "product_id": 88, "sku": "100", "customization_id": "CUSTOM-1",
         "email": "PRIVATE@EXAMPLE.COM"},
        {"id": 2, "variant_id": 55, "fulfillment_provider": ""},
    ],
}
PRINTIFY = {
    "id": "synthetic-printify-order", "status": "fulfilled",
    "metadata": {"shop_order_id": "91001"},
    "address_to": {"first_name": "PRIVATE", "address1": "PRIVATE ADDRESS"},
    "line_items": [{"id": "item-1", "quantity": 1}],
    "shipments": [{"carrier": "usps", "number": "SYNTH-TRACK-1",
                   "url": "https://private.example/SECRET"}],
}


class IntegrationReadbackTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "readback-staff", password="DEMO", is_staff=True,
        )
        cls.guest = get_user_model().objects.create_user("readback-guest", password="DEMO")
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/91001",
            order_name="#SYNTH-PB", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/91001",
            product_title="Synthetic ornament", quantity=1, fulfilled_sku="100",
            variant_title="Glass / 3x3", customization_id="CUSTOM-1",
        )

    def test_work_command_and_diagnostics_only_field_names(self):
        report = inspect_payload(SELLER)
        self.assertEqual(report["line_count"], 2)
        self.assertEqual(report["candidate_field_counts"]["product_base_id"], 1)
        self.assertEqual(report["candidate_field_counts"]["fulfillment_provider"], 0)
        self.assertFalse(report["provider_assignment_verified"])
        self.assertNotIn("PRIVATE-PROVIDER", str(report))
        self.assertNotIn("PRIVATE@EXAMPLE", str(report))
        self.assertEqual(report["rows"][1]["fields"], ["variant_id"])
        out = StringIO()
        with patch("routing.management.commands.inspect_teeinblue_product_base.fetch_order_detail",
                   return_value=SELLER) as fetch:
            call_command("inspect_teeinblue_product_base", "9001", stdout=out)
        fetch.assert_called_once_with("9001", include_customization=True)
        self.assertFalse(json.loads(out.getvalue())["provider_assignment_verified"])
        self.assertNotIn("PRIVATE", out.getvalue())

    @patch.dict(os.environ, {"SHOPIFY_SHOP": "demo.myshopify.com"})
    def test_diagnostics_in_order_ui_no_provider_inference(self):
        url = reverse("routing:staging_review", args=[self.order.pk])
        self.client.force_login(self.staff)
        with patch("routing.product_base_diagnostics.fetch_order_detail", return_value=SELLER) as get:
            res = self.client.post(url, {"integration_action": "product_base"})
            self.assertContains(res, "product_base_id")
            self.assertContains(res, "GET Teeinblue thành công")
            self.assertNotContains(res, "PRIVATE-PROVIDER")
            get.assert_called_once_with("91001", include_customization=True)
        self.assertFalse(TeeinblueProviderAssignment.objects.exists())
        wrong = dict(SELLER, platform_order_id="333")
        with patch("routing.product_base_diagnostics.fetch_order_detail", return_value=wrong):
            res = self.client.post(url, {"integration_action": "product_base"})
            self.assertNotContains(res, "GET Teeinblue thành công")
        self.assertFalse(TeeinblueProviderAssignment.objects.exists())

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "SYNTHETIC-SECRET"})
    @patch("routing.printify_order_observation._get_json", return_value=PRINTIFY)
    def test_verified_readback_preview_save_refresh_and_duplicate_block(self, get):
        kw = dict(order=self.order, shop_id="123", provider_order_id=PRINTIFY["id"],
                  actor=self.staff)
        report = observe_printify_order(**kw)
        self.assertFalse(report["saved"])
        self.assertEqual(report["tracking_count"], 1)
        self.assertNotIn("PRIVATE ADDRESS", str(report))
        self.assertNotIn("https://", str(report))
        self.assertFalse(PrintifyOrderObservation.objects.exists())
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0],
                         "https://api.printify.com/v1/shops/123/orders/synthetic-printify-order.json")
        observe_printify_order(**kw, persist=True)
        get.return_value = dict(PRINTIFY, status="in-production", shipments=[])
        observe_printify_order(**kw, persist=True)
        self.assertEqual(PrintifyOrderObservation.objects.count(), 1)
        saved = PrintifyOrderObservation.objects.get()
        self.assertEqual(saved.provider_status, "in-production")
        self.assertEqual(saved.tracking_count, 0)
        self.assertTrue(assess_pilot_gates(self.line)["hard_blocked"])
        self.assertTrue(any("Đã có đơn Printify liên kết" in s
                            for s in assess_pilot_gates(self.line)["issues"]))
        self.assertIn("PROVIDER_ORDER_EXISTS",
                      [x["code"] for x in build_production_readiness(self.order)["blockers"]])
        with self.assertRaises(PilotGateError):
            request_pilot_review(line_id=self.line.pk, actor=self.staff,
                                 rationale="Synthetic test duplicate blocker", confirmed=True)
        self.assertFalse(PilotDispatchIntent.objects.exists())
        self.assertFalse(FulfillmentOrder.objects.exists())
        self.assertFalse(ProviderDispatchAttempt.objects.exists())

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "SYNTHETIC-SECRET"})
    @patch("routing.printify_order_observation._get_json")
    def test_mismatched_ids_and_unsafe_id_never_save(self, get):
        for payload in (
            dict(PRINTIFY, id="wrong"),
            dict(PRINTIFY, metadata={"shop_order_id": "91002"}),
            dict(PRINTIFY, metadata={"shop_order_id": "#SYNTH-PB"}),
            dict(PRINTIFY, line_items={}),
        ):
            get.return_value = payload
            with self.assertRaises(ProviderProbeError):
                observe_printify_order(order=self.order, shop_id="123",
                    provider_order_id=PRINTIFY["id"], actor=self.staff, persist=True)
        calls = get.call_count
        with self.assertRaises(ProviderProbeError):
            observe_printify_order(order=self.order, shop_id="123",
                provider_order_id="../bad", actor=self.staff, persist=True)
        self.assertEqual(get.call_count, calls)
        self.assertFalse(PrintifyOrderObservation.objects.exists())

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "SYNTHETIC-SECRET"})
    @patch("routing.printify_order_observation._get_json", return_value=PRINTIFY)
    def test_staff_ui_get_no_network_post_requires_confirmation_and_csrf(self, get):
        url = reverse("routing:staging_review", args=[self.order.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(url), "Đối soát đơn Printify")
        get.assert_not_called()
        body = {"printify_shop_id": "123", "printify_order_id": PRINTIFY["id"]}
        res = self.client.post(url, {**body, "integration_action": "printify_save"})
        self.assertContains(res, "Cần xác nhận")
        get.assert_not_called()
        with patch("requests.post") as post:
            res = self.client.post(url, {**body, "integration_action": "printify_preview"})
            self.assertContains(res, "SYNTH-TRACK-1")
            self.assertNotContains(res, "PRIVATE ADDRESS")
            self.assertNotContains(res, "private.example")
            self.assertFalse(PrintifyOrderObservation.objects.exists())
            res = self.client.post(url, {**body, "integration_action": "printify_save",
                                         "confirm_observation": "yes"})
            self.assertContains(res, "Đã lưu")
            post.assert_not_called()
        self.assertEqual(PrintifyOrderObservation.objects.count(), 1)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(url, {**body, "integration_action": "printify_preview"}).status_code, 403)
