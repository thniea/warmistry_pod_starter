"""The Shopify review must visibly expose the new default-or-override UI.

Regression target: previously the route link was buried below two large cards,
so users could reasonably believe the updated workflow had not been installed.
"""
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging


class ShopifyReviewEntryPointTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="routing-ui-staff", password="SyntheticTestOnly!", is_staff=True
        )
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/55123",
            order_name="#TEST-55123", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order,
            shopify_line_gid="gid://shopify/LineItem/55123",
            product_title="Synthetic Glass Ornament",
            quantity=1,
            fulfilled_sku="SYNTH-GLASS",
            variant_title="Glass / 3x3",
        )

    def test_route_action_is_visible_before_shopify_status(self):
        self.client.force_login(self.staff)
        url = reverse("routing:staging_review", args=[self.order.pk])
        choice = reverse("routing:staging_routing_choice", args=[
            self.order.pk, self.line.pk,
        ])
        with patch("requests.get") as get, patch("requests.post") as post:
            response = self.client.get(url)
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Điều phối nhà in theo Teeinblue")
        self.assertContains(response, "Mở Giữ nhà in / Đổi nhà in")
        self.assertContains(response, choice)
        self.assertContains(response, "Chưa ghi nhận Product Base")
        html = response.content.decode("utf-8")
        self.assertLess(
            html.index("Điều phối nhà in theo Teeinblue"),
            html.index("Trạng thái Shopify</h2>"),
        )
        self.assertIn("<details", html)
        self.assertIn("Biên bản xác minh tình trạng nhà in gốc", html)

    def test_fulfilled_order_still_has_no_live_dispatch_button(self):
        self.order.fulfillment_status = "FULFILLED"
        self.order.save(update_fields=["fulfillment_status"])
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("routing:staging_review", args=[self.order.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Chưa có nút gửi sản xuất thật")
        self.assertNotContains(response, 'name="send_order"')

    def test_staff_only(self):
        self.assertEqual(
            self.client.get(
                reverse("routing:staging_review", args=[self.order.pk])
            ).status_code, 302,
        )
