"""Phase 2 tests: fail-closed rules and no remote writes (no live API calls)."""
import os
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import TestCase

from pod.models import CustomerOrder, OrderItem, ProductCategory
from routing.real_order_preflight import check_order_readiness
from routing.teeinblue_readonly import TeeinblueReadError, fetch_order_structure
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging


class RealOrderPreflightTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.category = ProductCategory.objects.create(code="MUG-TEST", name="Test mugs")
        cls.order = CustomerOrder.objects.create(
            order_number="#WIT9999",
            shopify_order_gid="gid://shopify/Order/9999",
            customer_name="Synthetic only",
            customer_email="synthetic@example.test",
            shipping_address="Synthetic only",
            total_amount="20.00",
            currency_code="USD",
            financial_status="PAID",
        )
        cls.item = OrderItem.objects.create(
            order=cls.order,
            product_name="Synthetic personalized mug",
            category=cls.category,
            quantity=1,
            unit_price="20.00",
            shopify_line_item_gid="gid://shopify/LineItem/9999",
        )
        cls.stage = ShopifyOrderStaging.objects.create(
            shopify_order_gid=cls.order.shopify_order_gid,
            order_name=cls.order.order_number,
            financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        ShopifyLineStaging.objects.create(
            shopify_line_gid=cls.item.shopify_line_item_gid,
            order=cls.stage,
            product_title="Synthetic personalized mug",
            quantity=1,
            fulfilled_sku="TEST-MUG",
        )

    def test_shopify_unfulfilled_does_not_authorize_rerouting(self):
        review = check_order_readiness(self.order, "DREAMSHIP")
        self.assertFalse(review.ready_to_send)
        self.assertTrue(any("nhà in gốc" in x for x in review.blockers))
        self.assertTrue(any("file in" in x for x in review.blockers))

    def test_fulfilled_shopify_order_is_explicitly_blocked(self):
        self.stage.fulfillment_status = "FULFILLED"
        self.stage.save(update_fields=["fulfillment_status"])
        review = check_order_readiness(self.order, "DREAMSHIP")
        self.assertTrue(any("FULFILLED" in x for x in review.blockers))
        self.assertFalse(review.ready_to_send)

    def test_unsupported_provider_is_blocked(self):
        review = check_order_readiness(self.order, "UNKNOWN-WORKSHOP")
        self.assertTrue(any("Printify" in x for x in review.blockers))

    def test_no_side_effects_from_preflight(self):
        from routing.models import ProviderDispatchAttempt
        from pod.models import FulfillmentOrder
        check_order_readiness(self.order, "DREAMSHIP")
        self.assertFalse(FulfillmentOrder.objects.filter(order=self.order).exists())
        self.assertFalse(ProviderDispatchAttempt.objects.filter(order=self.order).exists())

    def test_teeinblue_requires_confirmed_seller_url(self):
        with patch.dict(os.environ, {
            "TEEINBLUE_API_KEY": "EXAMPLE-ONLY",
            "TEEINBLUE_ORDER_GET_URL_TEMPLATE": "",
        }):
            with self.assertRaises(TeeinblueReadError):
                fetch_order_structure("WIT9999")

    @patch("routing.teeinblue_readonly.requests.get")
    def test_teeinblue_probe_only_gets_allowlisted_url(self, fake_get):
        response = Mock(status_code=200, ok=True)
        response.json.return_value = {"order": {"status": "test"}}
        fake_get.return_value = response
        with patch.dict(os.environ, {
            "TEEINBLUE_API_KEY": "EXAMPLE-ONLY",
            "TEEINBLUE_ORDER_GET_URL_TEMPLATE":
                "https://api.teeinblue.com/openapi/v1/orders/{order_id}?shop={shop}",
            "SHOPIFY_SHOP": "example.myshopify.com",
        }):
            result = fetch_order_structure("WIT9999")
        self.assertEqual(result["kind"], "object")
        fake_get.assert_called_once()
        self.assertTrue(fake_get.call_args.kwargs["allow_redirects"] is False)
        self.assertNotIn("test", str(result))

    @patch("routing.teeinblue_readonly.requests.get")
    def test_teeinblue_rejects_external_hosts_without_network(self, fake_get):
        with patch.dict(os.environ, {
            "TEEINBLUE_API_KEY": "EXAMPLE-ONLY",
            "TEEINBLUE_ORDER_GET_URL_TEMPLATE":
                "https://evil.example/openapi/v1/orders/{order_id}",
        }):
            with self.assertRaises(TeeinblueReadError):
                fetch_order_structure("WIT9999")
        fake_get.assert_not_called()
