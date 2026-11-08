"""Provider mapping regression tests; no external requests or production writes."""
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from pod.models import Workshop
from routing.models import ProviderManualVerification, ProviderProductMapping
from routing.shopify_mapping_preview import preview_staged_order
from shopify_staging.management.commands.sync_shopify_recent import QUERY
from shopify_staging.models import (
    ShopifyFulfillmentSnapshot, ShopifyLineStaging, ShopifyOrderStaging,
)


class ShopifyProductMappingPreviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="sku-reviewer", password="TestOnlyPass45!", is_staff=True,
        )
        cls.source = Workshop.objects.create(
            code="DREAMSHIP", name="Dreamship"
        )
        cls.target = Workshop.objects.create(
            code="PRINTWAY", name="Printway"
        )
        cls.stage = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/175",
            order_name="#WIT1175",
            financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            shopify_line_gid="gid://shopify/LineItem/175",
            order=cls.stage,
            product_title="Test Ornament",
            quantity=1,
            fulfilled_sku="16301",
            shopify_sku="4nv_test",
            variant_title="Heart Glass / Glass / 3x3",
            design_url="https://example.test/design.png",
        )
        cls.snapshot = ShopifyFulfillmentSnapshot.objects.create(
            order=cls.stage,
            financial_status="PAID",
            fulfillment_status="UNFULFILLED",
            fulfillment_count=0,
            tracking_count=0,
        )
        ProviderManualVerification.objects.create(
            line=cls.line,
            original_provider="DREAMSHIP",
            requested_provider="PRINTWAY",
            source_state=ProviderManualVerification.NOT_SENT,
            verified_by=cls.staff,
            snapshot_checked_at=cls.snapshot.checked_at,
            evidence_reference="Checked original provider dashboard",
        )

    def check_first(self):
        return preview_staged_order(self.stage)["lines"][0]

    def test_shopify_query_includes_purchased_variant_and_sku(self):
        self.assertIn("variantTitle", QUERY)
        self.assertIn("sku customAttributes", QUERY)

    def test_no_guess_when_missing_mapping(self):
        result = self.check_first()
        self.assertIsNone(result["mapping"])
        self.assertEqual(result["target"], "PRINTWAY")
        self.assertTrue(any("Chưa có ánh xạ" in issue for issue in result["issues"]))

    def test_wrong_material_variant_does_not_match(self):
        ProviderProductMapping.objects.create(
            source_sku="16301",
            source_variant="Heart Ceramic / Ceramic / 3x3",
            provider=self.target,
            catalog_item_id="CERAMIC",
            variant_id="CERAMIC",
            print_area_key="front",
            is_verified=True,
        )
        self.assertIsNone(self.check_first()["mapping"])

    def test_verified_exact_mapping_found_but_not_dispatched(self):
        mapping = ProviderProductMapping.objects.create(
            source_sku="16301",
            source_variant="Heart Glass / Glass / 3x3",
            provider=self.target,
            catalog_item_id="GLASS-PRODUCT",
            variant_id="GLASS-VARIANT",
            print_area_key="front",
            is_verified=True,
        )
        result = self.check_first()
        self.assertEqual(result["mapping"], mapping)
        self.assertEqual(result["original"], "DREAMSHIP")
        self.assertEqual(result["target"], "PRINTWAY")
        self.assertFalse(preview_staged_order(self.stage)["can_send"])
        self.assertTrue(any("file thiết kế" in issue for issue in result["issues"]))

    def test_unverified_mapping_only_candidate(self):
        mapping = ProviderProductMapping.objects.create(
            source_sku="16301",
            source_variant="Heart Glass / Glass / 3x3",
            provider=self.target,
            catalog_item_id="UNKNOWN",
            variant_id="UNKNOWN",
            print_area_key="front",
            is_verified=False,
        )
        result = self.check_first()
        self.assertIsNone(result["mapping"])
        self.assertEqual(result["candidate"], mapping)
        self.assertTrue(any("chưa được xác minh" in issue for issue in result["issues"]))

    def test_shopify_fulfilled_remains_blocked(self):
        self.snapshot.fulfillment_status = "FULFILLED"
        self.snapshot.fulfillment_count = 1
        self.snapshot.save()
        result = self.check_first()
        self.assertTrue(any("không ở trạng thái" in issue for issue in result["issues"]))
        self.assertTrue(any("Fulfillment" in issue for issue in result["issues"]))

    def test_stale_shopify_snapshot_adds_blocker(self):
        ShopifyFulfillmentSnapshot.objects.filter(pk=self.snapshot.pk).update(
            checked_at=timezone.now() - timedelta(hours=1)
        )
        result = self.check_first()
        self.assertTrue(any("30 phút" in issue for issue in result["issues"]))

    def test_empty_variant_never_matches_generic_mapping(self):
        ProviderProductMapping.objects.create(
            source_sku="16301",
            source_variant="",
            provider=self.target,
            catalog_item_id="GENERIC",
            variant_id="GENERIC",
            print_area_key="front",
            is_verified=True,
        )
        self.line.variant_title = ""
        self.line.save(update_fields=["variant_title"])
        result = self.check_first()
        self.assertIsNone(result["mapping"])
        self.assertTrue(any("Thiếu tiêu đề biến thể" in issue for issue in result["issues"]))
