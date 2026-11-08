"""Offline tests for batched routing previews and fail-closed behavior."""
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from pod.models import FulfillmentOrder, Workshop
from routing.audit import build_batch_audit, write_batch_csv
from routing.models import ProviderManualVerification, ProviderProductMapping
from routing.shopify_mapping_preview import preview_staged_order
from shopify_staging.models import (
    ShopifyFulfillmentSnapshot, ShopifyLineStaging, ShopifyOrderStaging,
)


class BatchRoutingAuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="audit-staff", password="SyntheticOnlyPass45!", is_staff=True
        )
        cls.printify = Workshop.objects.create(code="PRINTIFY", name="Printify")
        cls.stage = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/1199",
            order_name="#WIT1199", financial_status="PAID",
            fulfillment_status="FULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            shopify_line_gid="gid://shopify/LineItem/1199",
            order=cls.stage, product_title="Synthetic ornament",
            quantity=1, fulfilled_sku="16301",
            variant_title="Heart Glass / Glass / 3x3",
            design_url="https://example.test/do-not-export-private-design.png",
        )
        cls.snapshot = ShopifyFulfillmentSnapshot.objects.create(
            order=cls.stage, financial_status="PAID",
            fulfillment_status="FULFILLED", fulfillment_count=1,
            tracking_count=1, fulfillment_order_access="UNAVAILABLE",
        )
        cls.mapping = ProviderProductMapping.objects.create(
            source_sku="16301", source_variant="Heart Glass / Glass / 3x3",
            provider=cls.printify, catalog_item_id="2769", variant_id="407765",
            print_provider_id="39", print_area_key="", is_active=False,
            is_verified=False,
        )

    def test_fulfilled_order_never_becomes_dispatch_ready(self):
        result = build_batch_audit()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["orders"][0]["state"], "FULFILLED")
        self.assertFalse(result["can_send"])
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_staging_fulfilled_without_snapshot_is_blocked(self):
        self.snapshot.delete()
        report = build_batch_audit()
        self.assertEqual(report["orders"][0]["state"], "FULFILLED_STAGING")
        self.assertFalse(report["can_send"])
        issue_list = preview_staged_order(self.stage)["lines"][0]["issues"]
        self.assertTrue(any("Staging" in issue for issue in issue_list))
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_partially_fulfilled_staging_without_snapshot_is_blocked(self):
        self.snapshot.delete()
        self.stage.fulfillment_status = "PARTIALLY_FULFILLED"
        self.stage.save(update_fields=["fulfillment_status"])
        self.assertEqual(build_batch_audit()["orders"][0]["state"], "FULFILLED_STAGING")

    def test_conflicting_staging_and_snapshot_is_blocked(self):
        self.snapshot.fulfillment_status = "UNFULFILLED"
        self.snapshot.fulfillment_count = 0
        self.snapshot.tracking_count = 0
        self.snapshot.save()
        report = build_batch_audit()
        row = report["orders"][0]
        self.assertEqual(row["state"], "FULFILLED_STAGING")
        self.assertEqual(row["staging_fulfillment"], "FULFILLED")
        self.assertEqual(row["snapshot_fulfillment"], "UNFULFILLED")
        self.assertFalse(report["can_send"])

    def test_inactive_mapping_visible_without_selecting_target(self):
        line = preview_staged_order(self.stage)["lines"][0]
        self.assertEqual(line["target"], "")
        self.assertEqual(line["provider_options"][0]["status"], "INACTIVE")
        self.assertIsNone(line["candidate"])

    def test_selected_inactive_mapping_has_specific_blocker(self):
        ProviderManualVerification.objects.create(
            line=self.line, original_provider="DREAMSHIP",
            requested_provider="PRINTIFY", source_state="ALREADY_SENT",
            evidence_reference="Synthetic staff verification",
            verified_by=self.staff, snapshot_checked_at=self.snapshot.checked_at,
        )
        line = preview_staged_order(self.stage)["lines"][0]
        self.assertEqual(line["candidate"], self.mapping)
        self.assertIsNone(line["mapping"])
        self.assertTrue(any("không hoạt động" in issue for issue in line["issues"]))

    def test_stale_snapshot_flagged(self):
        self.stage.fulfillment_status = "UNFULFILLED"
        self.stage.save(update_fields=["fulfillment_status"])
        self.snapshot.fulfillment_status = "UNFULFILLED"
        self.snapshot.fulfillment_count = 0
        self.snapshot.tracking_count = 0
        self.snapshot.save()
        ShopifyFulfillmentSnapshot.objects.filter(pk=self.snapshot.pk).update(
            checked_at=timezone.now() - timedelta(hours=2)
        )
        self.assertEqual(build_batch_audit()["orders"][0]["state"], "STALE")

    def test_missing_fulfillment_order_scope_is_explicit(self):
        self.stage.fulfillment_status = "UNFULFILLED"
        self.stage.save(update_fields=["fulfillment_status"])
        self.snapshot.fulfillment_status = "UNFULFILLED"
        self.snapshot.fulfillment_count = 0
        self.snapshot.tracking_count = 0
        self.snapshot.save()
        report = build_batch_audit()
        self.assertEqual(report["orders"][0]["state"], "FO_UNAVAILABLE")
        self.assertFalse(report["can_send"])

    def test_csv_safe_and_does_not_contain_artwork_url(self):
        result = build_batch_audit()
        result["orders"][0]["name"] = "=HYPERLINK('malicious')"
        output = StringIO()
        write_batch_csv(result, output)
        self.assertIn("'=HYPERLINK", output.getvalue())
        self.assertNotIn("do-not-export-private-design", output.getvalue())
        self.assertNotIn("gid://shopify", output.getvalue())

    def test_staff_only_dashboard_and_csv(self):
        url = reverse("routing:batch_audit")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "#WIT1199")
        self.assertContains(page, "Không hoạt động")
        self.assertNotContains(page, "do-not-export-private-design")
        csv_response = self.client.get(url + "?format=csv")
        self.assertEqual(csv_response.status_code, 200)
        self.assertIn("attachment", csv_response["Content-Disposition"])
        self.assertNotIn(b"do-not-export-private-design", csv_response.content)

    def test_batch_command_without_external_api_calls(self):
        with patch("requests.post") as outgoing:
            output = StringIO()
            call_command("audit_routing_readiness", limit=100, stdout=output)
            outgoing.assert_not_called()
        self.assertIn("FULFILLED", output.getvalue())
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audit.csv"
            call_command("audit_routing_readiness", limit=100, csv=str(path),
                         stdout=StringIO())
            self.assertTrue(path.exists())
            self.assertNotIn("do-not-export-private-design",
                             path.read_text(encoding="utf-8-sig"))
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_limits_fail_closed(self):
        for invalid in (0, 501):
            with self.assertRaises(ValueError):
                build_batch_audit(limit=invalid)

    def test_disabled_provider_does_not_appear_verified(self):
        self.mapping.is_active = True
        self.mapping.is_verified = True
        self.mapping.print_area_key = "front"
        self.mapping.save()
        self.printify.active = False
        self.printify.save(update_fields=["active"])
        option = preview_staged_order(self.stage)["lines"][0]["provider_options"][0]
        self.assertEqual(option["status"], "PROVIDER_INACTIVE")
        self.assertFalse(option["reviewed"])
