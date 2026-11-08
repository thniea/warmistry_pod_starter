"""Reusable SKU matrix: no external writes, no order dispatch."""
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from pod.models import Workshop
from shopify_staging.models import ShopifyLineStaging, ShopifyOrderStaging
from routing.mapping_matrix import build_mapping_matrix
from routing.models import ProviderProductMapping


class ReusableSkuMappingMatrixTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="matrix_staff", password="DemoPasswordNoRealKeys!",
            is_staff=True,
        )
        cls.printify = Workshop.objects.create(code="PRINTIFY", name="Printify")
        cls.dreamship = Workshop.objects.create(code="DREAMSHIP", name="Dreamship")
        cls.printway = Workshop.objects.create(code="PRINTWAY", name="Printway")
        cls.order1 = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/3001",
            order_name="#MATRIX-3001", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.order2 = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/3002",
            order_name="#MATRIX-3002", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        for order, suffix in ((cls.order1, "1"), (cls.order2, "2")):
            ShopifyLineStaging.objects.create(
                shopify_line_gid=f"gid://shopify/LineItem/300{suffix}",
                order=order,
                product_title="Heart Glass Ornament",
                quantity=2,
                fulfilled_sku="16301",
                variant_title="Heart Glass / Glass / 3x3",
                design_url="https://example.test/test-only-art.png",
            )
        ShopifyLineStaging.objects.create(
            shopify_line_gid="gid://shopify/LineItem/3003",
            order=cls.order2,
            product_title="Heart Ceramic Ornament",
            quantity=1,
            fulfilled_sku="16301",
            variant_title="Heart Ceramic / Ceramic / 3x3",
        )

    def _printify_mapping(self, **fields):
        data = {
            "source_sku": "16301",
            "source_variant": "Heart Glass / Glass / 3x3",
            "provider": self.printify,
            "catalog_item_id": "2769",
            "variant_id": "407765",
            "print_area_key": "front",
            "is_verified": True,
            "print_provider_id": "39",
        }
        data.update(fields)
        return ProviderProductMapping.objects.create(**data)

    def test_one_mapping_reused_for_multiple_orders_same_variant(self):
        mapping = self._printify_mapping()
        matrix = build_mapping_matrix()
        rows = [row for row in matrix["rows"] if row["variant"].startswith("Heart Glass")]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["order_count"], 2)
        self.assertEqual(rows[0]["line_count"], 2)
        self.assertEqual(rows[0]["quantity"], 4)
        self.assertEqual(rows[0]["providers"][0]["mapping"], mapping)
        self.assertTrue(rows[0]["providers"][0]["reviewed"])
        self.assertFalse(matrix["can_send"])

    def test_ceramic_not_treated_as_glass(self):
        self._printify_mapping()
        matrix = build_mapping_matrix()
        ceramic = next(row for row in matrix["rows"] if "Ceramic" in row["variant"])
        self.assertEqual(ceramic["providers"][0]["status"], "MISSING")

    def test_missing_printify_subprovider_blocks_existing_verified_flag(self):
        self._printify_mapping(print_provider_id="")
        matrix = build_mapping_matrix()
        glass = next(row for row in matrix["rows"] if "Glass" in row["variant"])
        self.assertEqual(glass["providers"][0]["status"], "INCOMPLETE")
        self.assertFalse(glass["providers"][0]["reviewed"])

    def test_unverified_mapping_is_not_ready(self):
        self._printify_mapping(is_verified=False)
        matrix = build_mapping_matrix()
        glass = next(row for row in matrix["rows"] if "Glass" in row["variant"])
        self.assertEqual(glass["providers"][0]["status"], "REVIEW")
        self.assertFalse(glass["providers"][0]["reviewed"])

    def test_inactive_mapping_is_not_usable(self):
        self._printify_mapping(is_active=False)
        matrix = build_mapping_matrix()
        glass = next(row for row in matrix["rows"] if "Glass" in row["variant"])
        self.assertEqual(glass["providers"][0]["status"], "INACTIVE")
        self.assertFalse(glass["providers"][0]["reviewed"])

    def test_printify_admin_validation_requires_real_subprovider_id(self):
        obj = self._printify_mapping(print_provider_id="")
        with self.assertRaises(ValidationError):
            obj.full_clean()

    def test_printify_admin_validation_rejects_nonnumeric_blueprint(self):
        obj = self._printify_mapping(
            catalog_item_id="TeEINBLUE-SKU",
            print_provider_id="39",
        )
        with self.assertRaises(ValidationError):
            obj.full_clean()

    def test_review_page_requires_staff_and_has_no_side_effects(self):
        url = reverse("routing:mapping_matrix")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        before = ProviderProductMapping.objects.count()
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ma trận ánh xạ SKU")
        self.assertContains(response, "16301")
        self.assertContains(response, "Heart Glass")
        self.assertEqual(ProviderProductMapping.objects.count(), before)

    def test_no_shopify_identifiers_leaked_beyond_order_names(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("routing:mapping_matrix"))
        self.assertNotContains(response, "gid://shopify/Order/3001")
        self.assertNotContains(response, "gid://shopify/LineItem/3001")

    def test_matrix_limit_safety(self):
        with self.assertRaises(ValueError):
            build_mapping_matrix(max_lines=0)
        with self.assertRaises(ValueError):
            build_mapping_matrix(max_lines=1001)
