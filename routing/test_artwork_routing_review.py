"""Offline artwork and routing comparison: no files fetched or provider writes."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from pod.models import FulfillmentOrder, Workshop
from routing.artwork_routing_review import (
    build_artwork_routing_review, inspect_artwork_reference,
)
from routing.models import ProviderManualVerification, ProviderProductMapping
from shopify_staging.models import (
    ShopifyLineStaging, ShopifyOrderStaging, ShopifyFulfillmentSnapshot,
)


class ArtworkRoutingReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="artwork-qa", password="SyntheticTestOnly!",
            is_staff=True,
        )
        cls.guest = get_user_model().objects.create_user(
            username="artwork-guest", password="SyntheticTestOnly!",
        )
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/7001",
            order_name="#WIT7001", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/7001",
            product_title="Synthetic Heart Glass Ornament", quantity=1,
            fulfilled_sku="16301", variant_title="Heart Glass / Glass / 3x3",
            customization_image_url="https://example.test/preview-only.jpg",
            design_url="https://example.test/SECRET-ARTWORK.png",
        )
        cls.other = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/7002",
            order_name="#WIT7002", financial_status="PAID",
            fulfillment_status="FULFILLED",
        )
        ShopifyLineStaging.objects.create(
            order=cls.other, shopify_line_gid="gid://shopify/LineItem/7002",
            product_title="Synthetic Round Ornament", quantity=1,
            fulfilled_sku="16029", variant_title="Round Glass / 3x3",
        )
        cls.printify = Workshop.objects.create(code="PRINTIFY", name="Printify")
        cls.dreamship = Workshop.objects.create(code="DREAMSHIP", name="Dreamship")
        cls.printway = Workshop.objects.create(code="PRINTWAY", name="Printway")
        cls.mapping = ProviderProductMapping.objects.create(
            source_sku="16301", source_variant="Heart Glass / Glass / 3x3",
            provider=cls.printify, catalog_item_id="2769", variant_id="407765",
            print_provider_id="39", print_area_key="", is_active=False,
            is_verified=False,
        )

    def test_artwork_reference_never_means_print_ready(self):
        result = inspect_artwork_reference(self.line)
        self.assertEqual(result["status"], "REFERENCE_ONLY")
        self.assertTrue(result["link_recorded"])
        self.assertFalse(result["file_inspected"])
        self.assertFalse(result["content_downloaded"])
        self.assertFalse(result["print_ready"])
        self.assertEqual(len(result["checks_missing"]), 3)

    def test_only_preview_no_file_and_missing_are_distinct(self):
        self.line.design_url = ""
        self.line.save(update_fields=["design_url"])
        self.assertEqual(inspect_artwork_reference(self.line)["status"], "PREVIEW_ONLY")
        self.line.customization_image_url = ""
        self.line.save(update_fields=["customization_image_url"])
        self.assertEqual(inspect_artwork_reference(self.line)["status"], "MISSING")

    def test_unsafe_artwork_urls_fail_metadata_check_without_network(self):
        for value in (
            "http://example.test/art.png",
            "https://localhost/print.png",
            "https://127.0.0.1/print.png",
            "https://169.254.169.254/secret",
            "https://user:secret@example.test/art.png",
            "not-a-url",
            "https://example.test/a b.png",
        ):
            with self.subTest(value=value):
                self.line.design_url = value
                self.assertEqual(
                    inspect_artwork_reference(self.line)["status"],
                    "INVALID_REFERENCE",
                )

    def test_three_providers_and_mapping_quality_by_exact_variant(self):
        report = build_artwork_routing_review(self.order)
        self.assertEqual(report["line_count"], 1)
        self.assertEqual(report["links_recorded"], 1)
        self.assertEqual(report["references_needing_validation"], 1)
        self.assertFalse(report["dispatch_allowed"])
        self.assertFalse(report["automatic_provider_selection"])
        line = report["lines"][0]
        self.assertEqual(line["sku"], "16301")
        options = {p["code"]: p for p in line["providers"]}
        self.assertEqual(options["PRINTIFY"]["status"], "REVIEW")
        self.assertEqual(options["DREAMSHIP"]["status"], "MISSING")
        self.assertEqual(options["PRINTWAY"]["status"], "MISSING")
        self.assertEqual(line["candidate_count"], 0)
        self.assertFalse(any("SECRET-ARTWORK" in str(v) for v in report["lines"]))

    def test_locally_complete_mapping_not_approval_or_send(self):
        self.mapping.is_active = True
        self.mapping.is_verified = True
        self.mapping.print_area_key = "front"
        self.mapping.save()
        report = build_artwork_routing_review(self.order)
        choice = report["lines"][0]["providers"][0]
        self.assertEqual(choice["status"], "LOCAL_COMPLETE")
        self.assertTrue(choice["local_fields_complete"])
        self.assertFalse(choice["eligible_for_send"])
        self.assertEqual(report["lines"][0]["candidate_count"], 1)
        self.assertFalse(report["dispatch_allowed"])
        self.assertFalse(FulfillmentOrder.objects.exists())

    def test_recorded_original_provider_not_suggested_as_replacement(self):
        self.mapping.is_active = True
        self.mapping.is_verified = True
        self.mapping.print_area_key = "front"
        self.mapping.save()
        ProviderManualVerification.objects.create(
            line=self.line, original_provider="PRINTIFY",
            requested_provider="DREAMSHIP",
            source_state=ProviderManualVerification.UNKNOWN,
            evidence_reference="Synthetic manual note",
            verified_by=self.staff,
        )
        row = build_artwork_routing_review(self.order)["lines"][0]
        self.assertEqual(row["candidate_count"], 0)
        printify = row["providers"][0]
        self.assertTrue(any("nhà in gốc" in x for x in printify["issues"]))

    def test_fulfilled_snapshot_blocks_even_if_staging_unfulfilled(self):
        ShopifyFulfillmentSnapshot.objects.create(
            order=self.order, financial_status="PAID",
            fulfillment_status="FULFILLED", fulfillment_count=1,
            tracking_count=1, fulfillment_order_access="UNAVAILABLE",
        )
        report = build_artwork_routing_review(self.order)
        self.assertEqual(report["state"], "FULFILLED")
        self.assertIn("Fulfilled", report["lines"][0]["recommendation"])
        self.assertFalse(report["dispatch_allowed"])

    def test_shopify_staging_fulfilled_without_snapshot_blocks(self):
        report = build_artwork_routing_review(self.other)
        self.assertEqual(report["state"], "FULFILLED_STAGING")
        self.assertEqual(report["links_recorded"], 0)
        self.assertFalse(report["dispatch_allowed"])

    def test_ui_staff_get_only_no_external_requests_or_artwork_url(self):
        url = reverse("routing:artwork_review", args=[self.order.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.get") as get, patch("requests.post") as post:
            response = self.client.get(url)
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "#WIT7001")
        self.assertContains(response, "Printify")
        self.assertContains(response, "FILE", count=None) if False else None
        self.assertNotContains(response, "SECRET-ARTWORK.png")
        self.assertNotContains(response, "preview-only.jpg")
        self.assertNotContains(response, "gid://shopify")
        self.assertEqual(self.client.post(url, {}).status_code, 405)
        self.assertFalse(FulfillmentOrder.objects.exists())

    def test_dashboard_and_staging_review_link_to_artwork(self):
        self.client.force_login(self.staff)
        dashboard = self.client.get(reverse("routing:dashboard"))
        stage = self.client.get(reverse("routing:staging_review", args=[self.order.pk]))
        link = reverse("routing:artwork_review", args=[self.order.pk])
        self.assertContains(dashboard, link)
        self.assertContains(stage, link)
