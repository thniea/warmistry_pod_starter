"""Seller per-line customization sync; all network calls mocked."""
import os
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging
from routing.models import (
    TeeinblueArtworkSnapshot, TeeinblueOrderReconciliation,
    TeeinblueProviderAssignment, ProviderDispatchAttempt, PilotDispatchIntent,
)
from routing.teeinblue_artwork_sync import (
    compare_lines, sync_artwork, stored_artwork_report,
)
from routing.teeinblue_reconciliation import TeeinblueReconcileError
from routing.pilot_control import assess_pilot_gates
from pod.models import FulfillmentOrder

ORDER = {
    "id": 53516246, "platform_order_id": "7552774603035",
    "order_name": "#WIT1099", "platform_domain": "demo.myshopify.com",
    "financial_status": "paid", "fulfillment_status": "fulfilled",
    "email": "PRIVATE@MAIL.EXAMPLE",
    "line_items": [
        {"id": 50, "sku": "16301", "quantity": 1, "customization_id": "CUST-ONE",
         "design_url": "https://example.test/PRIVATE-DESIGN.png",
         "customization": {"text": "PRIVATE CUSTOMIZATION"}},
        {"id": 51, "sku": "SHOP-TWO", "quantity": 2, "customization_id": "CUST-TWO",
         "designs": [{"url": "https://example.test/PRIVATE-TWO.png"}]},
    ],
}


class TeeinblueArtworkSyncTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "art-sync-staff", password="TEST_ONLY", is_staff=True)
        cls.guest = get_user_model().objects.create_user(
            "art-sync-guest", password="TEST_ONLY")
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/7552774603035",
            order_name="#WIT1099", fulfillment_status="FULFILLED")
        cls.first = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/1",
            product_title="Synthetic Heart", quantity=1, customization_id="CUST-ONE",
            fulfilled_sku="16301", variant_title="Heart / Glass / 3x3",
            design_url="https://example.test/PRIVATE-SHOPIFY.png")
        cls.second = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/2",
            product_title="Synthetic Round", quantity=2, customization_id="CUST-TWO",
            fulfilled_sku="16029", shopify_sku="SHOP-TWO", variant_title="Round / Glass / 3x3",
            customization_image_url="https://example.test/PRIVATE-PREVIEW.png")

    def run_sync(self, data=ORDER, persist=False):
        with patch("routing.teeinblue_artwork_sync.fetch_order_detail", return_value=data) as get:
            result = sync_artwork(order=self.order, actor=self.staff,
                                  shop_name="demo.myshopify.com", persist=persist)
        get.assert_called_once_with(
            "53516246" if TeeinblueOrderReconciliation.objects.filter(
                order=self.order).exists() and not persist else "7552774603035",
            include_customization=True)
        return result

    def test_unique_customization_matches_even_reversed_order(self):
        data = dict(ORDER, line_items=list(reversed(ORDER["line_items"])))
        result = self.run_sync(data)
        first, second = result["rows"]
        self.assertEqual(first["remote_line_id"], "50")
        self.assertEqual(second["remote_line_id"], "51")
        self.assertEqual(first["match"], "MATCHED_CUSTOMIZATION")
        self.assertEqual(first["sku_status"], "FULFILLED_SKU_MATCH")
        self.assertEqual(second["sku_status"], "SHOPIFY_SKU_MATCH_ONLY")
        self.assertEqual(second["quantity_status"], "MATCH")
        self.assertEqual(first["variant_status"], "NOT_RETURNED")
        self.assertEqual(first["shopify_artwork"], "REFERENCE_ONLY")
        self.assertEqual(second["shopify_artwork"], "PREVIEW_ONLY")
        self.assertTrue(first["seller_design_reference_present"])
        self.assertTrue(second["seller_design_structure"])
        self.assertEqual(result["unmatched_remote_count"], 0)
        self.assertNotIn("PRIVATE", str(result))
        self.assertFalse(TeeinblueArtworkSnapshot.objects.exists())

    def test_never_matches_by_sku_or_ambiguous_id(self):
        data = dict(ORDER, line_items=[
            {"id": 50, "sku": "16301", "quantity": 1, "customization_id": "OTHER"},
            {"id": 51, "sku": "16029", "quantity": 2, "customization_id": "CUST-TWO"},
            {"id": 52, "sku": "16029", "quantity": 2, "customization_id": "CUST-TWO"},
        ])
        rows = self.run_sync(data)["rows"]
        self.assertEqual(rows[0]["match"], "NOT_FOUND")
        self.assertEqual(rows[1]["match"], "AMBIGUOUS")
        self.assertEqual(rows[1]["remote_line_id"], "")

    def test_local_duplicate_or_remote_duplicate_line_id_is_ambiguous(self):
        self.second.customization_id = "CUST-ONE"
        self.second.save()
        rows = self.run_sync()["rows"]
        self.assertEqual([r["match"] for r in rows], ["AMBIGUOUS", "AMBIGUOUS"])
        self.second.customization_id = "CUST-TWO"
        self.second.save()
        remote = [dict(x, id=50) for x in ORDER["line_items"]]
        rows = self.run_sync(dict(ORDER, line_items=remote))["rows"]
        self.assertEqual([r["match"] for r in rows], ["AMBIGUOUS", "AMBIGUOUS"])

    def test_mismatches_not_hidden_and_no_variant_inference(self):
        remote = [dict(ORDER["line_items"][0], sku="WRONG", quantity=4,
                       variant_title="Different variant"), ORDER["line_items"][1]]
        row = self.run_sync(dict(ORDER, line_items=remote))["rows"][0]
        self.assertEqual(row["sku_status"], "MISMATCH")
        self.assertEqual(row["quantity_status"], "MISMATCH")
        self.assertEqual(row["variant_status"], "MISMATCH")

    def test_save_refresh_and_local_change_stale_no_business_writes(self):
        result = self.run_sync(persist=True)
        self.assertTrue(result["saved"])
        self.assertEqual(TeeinblueArtworkSnapshot.objects.count(), 1)
        self.assertEqual(TeeinblueOrderReconciliation.objects.count(), 1)
        self.assertFalse(stored_artwork_report(self.order)["stale"])
        with patch("routing.teeinblue_artwork_sync.fetch_order_detail", return_value=ORDER) as get:
            sync_artwork(order=self.order, actor=self.staff,
                         shop_name="demo.myshopify.com", persist=True)
            get.assert_called_once_with("53516246", include_customization=True)
        self.assertEqual(TeeinblueArtworkSnapshot.objects.count(), 1)
        self.first.quantity = 2
        self.first.save(update_fields=["quantity"])
        self.assertTrue(stored_artwork_report(self.order)["stale"])
        self.assertFalse(TeeinblueProviderAssignment.objects.exists())
        self.assertFalse(PilotDispatchIntent.objects.exists())
        self.assertFalse(ProviderDispatchAttempt.objects.exists())
        self.assertFalse(FulfillmentOrder.objects.exists())
        self.assertFalse(assess_pilot_gates(self.first)["can_send"])

    def test_wrong_order_or_invalid_line_array_does_not_save(self):
        for data in (
            dict(ORDER, platform_order_id="999"),
            dict(ORDER, order_name="#OTHER"),
            dict(ORDER, platform_domain="different.myshopify.com"),
            dict(ORDER, line_items={}),
        ):
            with self.subTest(data_keys=list(data)), patch(
                "routing.teeinblue_artwork_sync.fetch_order_detail", return_value=data
            ):
                with self.assertRaises(TeeinblueReconcileError):
                    sync_artwork(order=self.order, actor=self.staff,
                                 shop_name="demo.myshopify.com", persist=True)
        self.assertFalse(TeeinblueArtworkSnapshot.objects.exists())
        self.assertFalse(TeeinblueOrderReconciliation.objects.exists())

    @patch.dict(os.environ, {"SHOPIFY_SHOP": "demo.myshopify.com"})
    def test_view_permissions_csrf_no_network_get_and_confirmed_save(self):
        url = reverse("routing:teeinblue_artwork_sync", args=[self.order.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("routing.teeinblue_artwork_sync.fetch_order_detail", return_value=ORDER) as get:
            self.assertEqual(self.client.get(url).status_code, 200)
            get.assert_not_called()
            res = self.client.post(url, {"action": "save"})
            self.assertContains(res, "Cần xác nhận")
            get.assert_not_called()
            res = self.client.post(url, {"action": "preview"})
            self.assertContains(res, "MATCHED_CUSTOMIZATION")
            self.assertFalse(TeeinblueArtworkSnapshot.objects.exists())
            res = self.client.post(url, {"action": "save", "confirm_save": "yes"})
            self.assertContains(res, "Đã lưu metadata")
            self.assertEqual(get.call_count, 2)
        self.assertNotContains(res, "PRIVATE-DESIGN")
        self.assertNotContains(res, "PRIVATE@MAIL")
        self.assertContains(res, "LIVE SEND DISABLED")
        self.assertEqual(TeeinblueArtworkSnapshot.objects.count(), 1)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(url, {"action": "preview"}).status_code, 403)
        with patch("routing.teeinblue_artwork_sync.fetch_order_detail") as get:
            self.assertContains(self.client.get(reverse(
                "routing:artwork_review", args=[self.order.pk])), url)
            get.assert_not_called()
