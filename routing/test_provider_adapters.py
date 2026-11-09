"""Offline adapter contract checks and live transport kill switch regression tests."""
import copy
import json
import os
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from pod.models import CustomerOrder, FulfillmentOrder, ShipmentTracking, EmailLog
from routing.dry_run_payload import build_demo_payload_preview, demo_default_selections
from routing.provider_adapters import build_provider_contract_previews
from routing.provider_transport import (
    ProductionDispatchDisabled, submit_provider_order, cancel_provider_order,
    update_shopify_fulfillment,
)
from routing.services import RoutingError


class ProviderAdapterOfflineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_superuser(
            "adapter-staff", "adapter@example.test", "SyntheticOnlyPass!"
        )
        call_command("demo_full_flow", stdout=StringIO())
        cls.order = CustomerOrder.objects.get(order_number="DEMO-ROUTE-001")

    def canonical(self):
        return build_demo_payload_preview(
            self.order, demo_default_selections(self.order)
        )

    def build(self):
        return build_provider_contract_previews(self.canonical())

    def test_three_adapters_and_one_dreamship_group(self):
        result = self.build()
        self.assertEqual(result["schema"], "warmistry.adapter.preview.v1")
        self.assertEqual(result["provider_count"], 1)
        self.assertEqual(len(result["providers"]), 3)
        by_provider = {p["provider"]: p for p in result["providers"]}
        self.assertFalse(by_provider["PRINTIFY"]["selected"])
        self.assertTrue(by_provider["DREAMSHIP"]["selected"])
        self.assertFalse(by_provider["PRINTWAY"]["selected"])
        self.assertEqual(by_provider["DREAMSHIP"]["line_count"], 2)
        self.assertEqual(by_provider["DREAMSHIP"]["status"], "BLOCKED_PREVIEW")
        self.assertFalse(result["dispatch_authorized"])
        self.assertFalse(by_provider["DREAMSHIP"]["send_enabled"])

    def test_dreamship_has_documented_fields_but_no_recipient(self):
        selected = next(p for p in self.build()["providers"] if p["selected"])
        shape = selected["request_shape"]
        self.assertTrue(shape["test_order"])
        self.assertTrue(shape["reference_id"].startswith("DRYRUN-"))
        self.assertIn("address", shape)
        self.assertEqual(len(shape["line_items"]), 2)
        self.assertFalse(selected["contract_verified_for_merchant"])
        self.assertFalse(selected["schema_validated"])

    def test_no_pii_or_artwork_or_secrets_in_output(self):
        serialized = json.dumps(self.build())
        for text in (
            self.order.customer_name, self.order.customer_email,
            self.order.shipping_address,
            "https://example.test/fake-artwork/", "Bearer ", "SIM-TRACK-",
        ):
            self.assertNotIn(text, serialized)
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_contract_preview_stable_and_does_not_write_or_call_api(self):
        original = self.canonical()
        with patch("requests.get") as get, patch("requests.post") as post:
            first = build_provider_contract_previews(original)
            second = build_provider_contract_previews(original)
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(first, second)
        self.assertEqual(FulfillmentOrder.objects.count(), 0)
        self.assertEqual(ShipmentTracking.objects.count(), 0)
        self.assertEqual(EmailLog.objects.count(), 0)

    def test_reject_real_order_mode_and_non_demo_identifier(self):
        cases = [
            {"order_reference": "#WIT1099"},
            {"dispatch_authorized": True},
            {"has_live_recipient": True},
            {"provider_order_schema": True},
            {"mode": "LIVE"},
            {"has_artwork_file": True},
        ]
        for updates in cases:
            with self.subTest(updates=updates):
                intent = copy.deepcopy(self.canonical())
                intent.update(updates)
                with self.assertRaises(RoutingError):
                    build_provider_contract_previews(intent)

    def test_unknown_or_duplicate_provider_rejected(self):
        intent = self.canonical()
        intent["groups"][0]["provider"] = "DANGEROUS"
        with self.assertRaises(RoutingError):
            build_provider_contract_previews(intent)
        intent = self.canonical()
        intent["groups"].append(copy.deepcopy(intent["groups"][0]))
        with self.assertRaises(RoutingError):
            build_provider_contract_previews(intent)

    def test_printify_contract_requires_numeric_ids_and_omits_address(self):
        intent = copy.deepcopy(self.canonical())
        group = intent["groups"][0]
        group["provider"] = "PRINTIFY"
        preview = build_provider_contract_previews(intent)
        selected = next(p for p in preview["providers"] if p["selected"])
        self.assertEqual(selected["provider"], "PRINTIFY")
        self.assertIsNone(selected["request_shape"]["line_items"][0]["blueprint_id"])
        self.assertTrue(any("Blueprint" in x for x in selected["blockers"]))
        self.assertFalse(selected["send_enabled"])
        self.assertIsNone(selected["request_shape"]["shipping_method"])
        self.assertIn("OMITTED", selected["request_shape"]["address_to"])

        for item in group["items"]:
            item["catalog_item_id"] = "1611"
            item["print_provider_id"] = "332"
            item["provider_variant_id"] = "112437"
        valid_ids = next(
            p for p in build_provider_contract_previews(intent)["providers"]
            if p["selected"]
        )
        self.assertEqual(
            valid_ids["request_shape"]["line_items"][0]["blueprint_id"], 1611
        )
        self.assertFalse(valid_ids["send_enabled"])
        self.assertFalse(valid_ids["contract_verified_for_merchant"])

    def test_printway_opaque_internal_only_no_fake_api_endpoint(self):
        intent = copy.deepcopy(self.canonical())
        intent["groups"][0]["provider"] = "PRINTWAY"
        selected = next(
            p for p in build_provider_contract_previews(intent)["providers"]
            if p["selected"]
        )
        self.assertIn("CHƯA XÁC MINH", selected["endpoint_reference"])
        self.assertIn("internal_items", selected["request_shape"])
        self.assertNotIn("line_items", selected["request_shape"])
        self.assertFalse(selected["schema_validated"])

    def test_live_write_barrier_irrespective_environment(self):
        with patch.dict(os.environ, {
            "PROVIDER_LIVE_SEND_ENABLED": "1",
            "WARMISTRY_ENABLE_LIVE_DISPATCH": "true",
        }):
            with patch("requests.post") as post, patch("requests.put") as put:
                for action in (
                    submit_provider_order, cancel_provider_order,
                    update_shopify_fulfillment,
                ):
                    with self.assertRaises(ProductionDispatchDisabled):
                        action(provider="DREAMSHIP", reference="DEMO-ROUTE-001")
                post.assert_not_called()
                put.assert_not_called()

    def test_staff_get_page_and_post_blocked(self):
        url = reverse("routing:adapter_preview")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.post") as post:
            response = self.client.get(url)
            post.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "BLOCKED_PREVIEW")
        self.assertContains(response, "Dreamship")
        self.assertNotContains(response, "adapter@example.test")
        self.assertNotContains(response, "https://example.test/fake-artwork/")
        self.assertEqual(self.client.post(url, {}).status_code, 405)
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_cli_output_with_mock_only_and_safe_export(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "provider.json"
            with patch("requests.get") as get, patch("requests.post") as post:
                call_command(
                    "preview_provider_contracts",
                    order="DEMO-ROUTE-001",
                    output=str(path), stdout=StringIO(),
                )
                get.assert_not_called()
                post.assert_not_called()
            result = json.loads(path.read_text(encoding="utf-8"))
            self.assertFalse(result["dispatch_authorized"])
            self.assertNotIn("adapter@example.test", path.read_text())

    def test_cli_rejects_non_demo_order(self):
        with self.assertRaises(CommandError):
            call_command(
                "preview_provider_contracts", order="#WIT1099",
                stdout=StringIO()
            )

    def test_already_simulated_order_stays_blocked(self):
        call_command("demo_full_flow", run=True, stdout=StringIO())
        report = self.build()
        self.assertFalse(report["dispatch_authorized"])
        selected = next(x for x in report["providers"] if x["selected"])
        self.assertTrue(any("lịch sử" in msg for msg in selected["blockers"]))
        self.assertEqual(FulfillmentOrder.objects.count(), 1)
