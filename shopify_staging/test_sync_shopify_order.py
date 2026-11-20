from io import StringIO
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from shopify_staging.models import ShopifyLineStaging, ShopifyOrderStaging


@patch.dict("os.environ", {
    "SHOPIFY_SHOP": "warmistry-demo.myshopify.com",
    "SHOPIFY_CLIENT_ID": "fake-client",
    "SHOPIFY_CLIENT_SECRET": "fake-secret",
})
class SyncShopifyOrderTests(TestCase):
    def sync(self, is_test):
        line = {
            "id": "gid://shopify/LineItem/2", "title": "Mug", "quantity": 1,
            "sku": "war_sample", "variantTitle": "White / 11oz",
            "customAttributes": [
                {"key": "_tib_fulfilled_sku", "value": "5257"},
                {"key": "_customization_id", "value": "demo-id"},
                {"key": "_tib_design_link_1", "value": "https://example.com/design.png"},
            ],
        }
        order = {
            "id": "gid://shopify/Order/1", "name": "#1001", "test": is_test,
            "lineItems": {"nodes": [line]},
        }
        with patch(
            "shopify_staging.management.commands.sync_shopify_order.requests.post",
            side_effect=[
                Mock(ok=True, **{"json.return_value": {"access_token": "fake-token"}}),
                Mock(ok=True, **{"json.return_value": {"data": {"orders": {"nodes": [order]}}}}),
            ],
        ):
            call_command("sync_shopify_order", order="1001", test_only=True, save=True, stdout=StringIO())

    def test_test_order_sync_keeps_variant_and_both_skus_without_duplicates(self):
        self.sync(True)
        self.sync(True)
        self.assertEqual(ShopifyOrderStaging.objects.count(), 1)
        line = ShopifyLineStaging.objects.get()
        self.assertEqual((line.shopify_sku, line.variant_title, line.fulfilled_sku),
                         ("war_sample", "White / 11oz", "5257"))
        self.assertEqual(line.design_url, "https://example.com/design.png")

    def test_test_only_rejects_non_test_order(self):
        with self.assertRaisesMessage(CommandError, "không đánh dấu đơn này là test"):
            self.sync(False)
        self.assertFalse(ShopifyOrderStaging.objects.exists())
