"""Strictly synthetic payload preview tests; never require live credentials."""
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from pod.models import CustomerOrder, FulfillmentOrder, EmailLog, ShipmentTracking
from routing.dry_run_payload import (
    build_demo_payload_preview, demo_default_selections,
)
from routing.services import RoutingError
from routing.models import ProviderProductMapping


class SyntheticPayloadPreviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_superuser(
            "payload-qa", "payload@example.test", "TestOnlyPassword!"
        )
        call_command("demo_full_flow", stdout=StringIO())
        cls.order = CustomerOrder.objects.get(order_number="DEMO-ROUTE-001")

    def preview(self):
        return build_demo_payload_preview(
            self.order, demo_default_selections(self.order)
        )

    def test_two_demo_lines_grouped_one_dreamship_intent(self):
        result = self.preview()
        self.assertEqual(result["schema"], "warmistry.internal.dry_run.v1")
        self.assertEqual(len(result["groups"]), 1)
        self.assertEqual(result["groups"][0]["provider"], "DREAMSHIP")
        self.assertEqual(len(result["groups"][0]["items"]), 2)
        self.assertFalse(result["dispatch_authorized"])
        self.assertFalse(result["provider_order_schema"])
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_no_customer_pii_or_artwork_url(self):
        report = json.dumps(self.preview())
        self.assertNotIn(self.order.customer_name, report)
        self.assertNotIn(self.order.customer_email, report)
        self.assertNotIn(self.order.shipping_address, report)
        self.assertNotIn("https://example.test/fake-artwork/", report)
        self.assertFalse(self.preview()["has_artwork_file"])

    def test_preview_is_repeatable_without_database_changes_or_network(self):
        with patch("requests.post") as post, patch("requests.get") as get:
            a = self.preview()
            b = self.preview()
            self.assertEqual(a, b)
            post.assert_not_called()
            get.assert_not_called()
        self.assertEqual(FulfillmentOrder.objects.count(), 0)
        self.assertEqual(ShipmentTracking.objects.count(), 0)
        self.assertEqual(EmailLog.objects.count(), 0)

    def test_real_order_flag_blocks_preview(self):
        choices = demo_default_selections(self.order)
        self.order.shopify_order_gid = "gid://shopify/Order/1234"
        self.order.save(update_fields=["shopify_order_gid"])
        with self.assertRaises(RoutingError):
            build_demo_payload_preview(self.order, choices)
        with self.assertRaises(RoutingError):
            demo_default_selections(self.order)

    def test_unverified_mapping_blocks_internal_payload(self):
        mapping_id = next(iter(demo_default_selections(self.order).values()))
        mapping = ProviderProductMapping.objects.get(pk=mapping_id)
        mapping.is_verified = False
        mapping.save(update_fields=["is_verified"])
        with self.assertRaises(RoutingError):
            self.preview()
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_missing_print_area_blocks_internal_payload(self):
        mapping_id = next(iter(demo_default_selections(self.order).values()))
        mapping = ProviderProductMapping.objects.get(pk=mapping_id)
        mapping.print_area_key = ""
        mapping.save(update_fields=["print_area_key"])
        with self.assertRaises(RoutingError):
            build_demo_payload_preview(
                self.order, {
                    item.pk: mapping_id for item in self.order.items.all()
                }
            )

    def test_requires_selections_for_every_item(self):
        choices = demo_default_selections(self.order)
        choices.pop(next(iter(choices)))
        with self.assertRaises(RoutingError):
            build_demo_payload_preview(self.order, choices)

    def test_readonly_ui_requires_staff_and_refuses_post(self):
        url = reverse("routing:demo_payload")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.post") as post:
            response = self.client.get(url)
            post.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SYNTHETIC_PREVIEW_ONLY")
        self.assertNotContains(response, "demo@example.test")
        self.assertNotContains(response, "https://example.test/fake-artwork")
        self.assertEqual(self.client.post(url, {}).status_code, 405)
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_cli_writes_local_synthetic_json(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "dry-run.json"
            with patch("requests.post") as post:
                call_command(
                    "preview_demo_payload", order="DEMO-ROUTE-001",
                    output=str(path), stdout=StringIO()
                )
                post.assert_not_called()
            doc = json.loads(path.read_text(encoding="utf-8"))
            self.assertFalse(doc["dispatch_authorized"])
            self.assertEqual(len(doc["groups"][0]["items"]), 2)
            self.assertNotIn("demo@example.test", path.read_text())

    def test_cli_rejects_non_demo_code(self):
        with self.assertRaises(CommandError):
            call_command(
                "preview_demo_payload", order="WIT1099",
                stdout=StringIO()
            )

    def test_still_available_after_local_simulation(self):
        call_command("demo_full_flow", run=True, stdout=StringIO())
        result = self.preview()
        self.assertTrue(result["previously_simulated"])
        self.assertFalse(result["dispatch_authorized"])
        self.assertEqual(FulfillmentOrder.objects.count(), 1)
