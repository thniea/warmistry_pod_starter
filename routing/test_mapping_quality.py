"""Mapping QA tests: synthetic data, no live catalog or provider writes."""
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from pod.models import Workshop, FulfillmentOrder
from routing.mapping_quality import (
    assess_mapping, build_mapping_quality, inspect_mapping_catalog_readonly,
)
from routing.models import ProviderProductMapping
from routing.provider_api import ProviderProbeError
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging


class MappingQualityReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "quality-staff", password="SyntheticTestOnly!", is_staff=True
        )
        cls.printify = Workshop.objects.create(code="PRINTIFY", name="Printify")
        cls.printway = Workshop.objects.create(code="PRINTWAY", name="Printway")
        cls.dreamship = Workshop.objects.create(code="DREAMSHIP", name="Dreamship")
        cls.stage = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/411",
            order_name="#TEST411", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            shopify_line_gid="gid://shopify/LineItem/411",
            order=cls.stage, product_title="Synthetic ornament",
            quantity=2, fulfilled_sku="16301",
            variant_title="Heart Glass / Glass / 3x3",
        )
        cls.mapping = ProviderProductMapping.objects.create(
            source_sku="16301",
            source_variant="Heart Glass / Glass / 3x3",
            provider=cls.printify,
            catalog_item_id="2769", variant_id="407765",
            print_provider_id="39", print_area_key="",
            is_active=False, is_verified=False,
        )

    def test_batch_counts_are_based_on_exact_physical_variants(self):
        report = build_mapping_quality()
        self.assertEqual(report["combinations"], 1)
        self.assertEqual(report["total_cells"], 3)
        self.assertEqual(report["configured"], 1)
        self.assertEqual(report["needs_review"], 1)
        self.assertEqual(report["missing"], 2)
        self.assertFalse(report["can_send"])

    def test_inactive_unverified_mapping_shows_all_issues(self):
        result = assess_mapping(self.mapping, "PRINTIFY")
        self.assertEqual(result["status"], "REVIEW")
        joined = " ".join(result["issues"])
        self.assertIn("không hoạt động", joined)
        self.assertIn("Chưa đánh dấu", joined)
        self.assertIn("vùng in", joined)
        self.assertFalse(result["can_send"])

    def test_complete_local_mapping_is_not_production_approval(self):
        self.mapping.is_active = True
        self.mapping.is_verified = True
        self.mapping.print_area_key = "front"
        self.mapping.save()
        result = assess_mapping(self.mapping, "PRINTIFY")
        self.assertEqual(result["status"], "LOCAL_COMPLETE")
        self.assertFalse(result["can_send"])
        self.assertFalse(build_mapping_quality()["can_send"])
        self.assertEqual(FulfillmentOrder.objects.count(), 0)

    def test_missing_printify_provider_id_is_reported_independently(self):
        self.mapping.print_provider_id = ""
        self.mapping.save()
        result = assess_mapping(self.mapping, "PRINTIFY")
        self.assertTrue(any("Print Provider ID" in x for x in result["issues"]))

    def test_matrix_page_shows_quality_and_is_staff_only(self):
        url = reverse("routing:mapping_matrix")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Chất lượng mapping")
        self.assertEqual(response.context["quality"]["configured"], 1)

    def test_cli_offline_does_not_call_network(self):
        with patch("requests.get") as get, patch("requests.post") as post:
            out = StringIO()
            call_command("review_mapping_catalog", limit=100, stdout=out)
            get.assert_not_called()
            post.assert_not_called()
        self.assertIn("ID=", out.getvalue())
        self.assertIn("không gửi đơn", out.getvalue())

    def test_online_requires_explicit_single_mapping_id(self):
        with patch("requests.get") as get:
            with self.assertRaises(CommandError):
                call_command("review_mapping_catalog", online=True, stdout=StringIO())
            get.assert_not_called()

    def test_invalid_printify_id_never_calls_catalog(self):
        self.mapping.catalog_item_id = "not-an-id"
        self.mapping.save()
        with patch("routing.printify_readiness.inspect_printify_variant_readiness") as fetch:
            with self.assertRaises(ProviderProbeError):
                inspect_mapping_catalog_readonly(self.mapping)
            fetch.assert_not_called()

    def test_printify_catalog_probe_never_updates_mapping(self):
        answer = {
            "us_shipping_listed": True,
            "blueprint_title": "Glass Ornament",
            "provider_title": "Catalog Printer",
            "variant_title": "Heart / One Size",
            "size_guide_measurements": [],
        }
        with patch("routing.printify_readiness.inspect_printify_variant_readiness", return_value=answer) as read:
            out = StringIO()
            call_command(
                "review_mapping_catalog", mapping_id=self.mapping.pk,
                online=True, stdout=out,
            )
            read.assert_called_once_with("2769", "39", "407765")
        self.mapping.refresh_from_db()
        self.assertFalse(self.mapping.is_verified)
        self.assertFalse(self.mapping.is_active)
        self.assertFalse(bool(self.mapping.print_area_key))
        self.assertEqual(FulfillmentOrder.objects.count(), 0)
        self.assertIn("CATALOG_US_LISTED", out.getvalue())

    def test_printway_variant_and_print_area_require_exact_matches(self):
        other = ProviderProductMapping.objects.create(
            source_sku="16301",
            source_variant="Heart Glass / Glass / 3x3",
            provider=self.printway,
            catalog_item_id="CSSGO", variant_id="VAR-01",
            print_area_key="front", is_verified=False, is_active=False,
        )
        catalog = {
            "name": "Synthetic glass ornament",
            "variants": [{
                "variant_id": "VAR-01", "variant_title": "Glass Heart 3x3",
                "locations": [{"areas": [{"key": "front"}, {"key": "back"}]}],
            }],
        }
        with patch("routing.printway_product_detail.inspect_printway_product", return_value=catalog) as fetch:
            result = inspect_mapping_catalog_readonly(other)
            fetch.assert_called_once_with("CSSGO")
        self.assertEqual(result["status"], "CATALOG_VARIANT_AREA_LISTED")
        self.assertFalse(result["can_send"])
        other.variant_id = "WRONG"
        other.save()
        with patch("routing.printway_product_detail.inspect_printway_product", return_value=catalog):
            with self.assertRaises(ProviderProbeError):
                inspect_mapping_catalog_readonly(other)

    def test_dreamship_catalog_requires_manual_review_without_api(self):
        other = ProviderProductMapping.objects.create(
            source_sku="16301", source_variant="Heart Glass / Glass / 3x3",
            provider=self.dreamship, catalog_item_id="CAT-TEST",
            variant_id="VAR-TEST", print_area_key="front",
        )
        with patch("requests.get") as get, patch("requests.post") as post:
            with self.assertRaises(ProviderProbeError):
                inspect_mapping_catalog_readonly(other)
            get.assert_not_called()
            post.assert_not_called()
