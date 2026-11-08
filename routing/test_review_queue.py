"""Safe Shopify review queue tests. All upstream Shopify responses are mocked."""
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from shopify_staging.fulfillment_api import ShopifyFulfillmentReadError
from shopify_staging.models import ShopifyOrderStaging, ShopifyFulfillmentSnapshot


def snapshot(name, *, status="UNFULFILLED", payment="PAID", records=0, tracking=0):
    return {
        "name": name,
        "financial_status": payment,
        "fulfillment_status": status,
        "fulfillment_count": records,
        "tracking_count": tracking,
        "fulfillment_statuses": [],
        "fulfillment_order_access": "UNAVAILABLE",
        "fulfillment_orders": [],
    }


class ShopifyReviewQueueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="queue-staff", password="TestOnlyPass45!",
            is_active=True, is_staff=True,
        )
        cls.done = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/991",
            order_name="#WIT-PAST",
            financial_status="PAID",
            fulfillment_status="FULFILLED",
        )
        cls.open = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/992",
            order_name="#WIT-OPEN",
            financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.unpaid = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/993",
            order_name="#WIT-UNPAID",
            financial_status="PENDING",
            fulfillment_status="UNFULFILLED",
        )

    def test_dashboard_only_lists_paid_unfulfilled_as_review_candidates(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("routing:dashboard"))
        self.assertEqual(response.status_code, 200)
        candidates = list(response.context["review_candidates"])
        self.assertEqual([x.order_name for x in candidates], ["#WIT-OPEN"])
        self.assertContains(response, "Đối soát và xác minh")

    def test_dashboard_requires_staff(self):
        self.assertEqual(
            self.client.get(reverse("routing:dashboard")).status_code, 302
        )

    @patch("shopify_staging.management.commands.refresh_shopify_review_queue.get_fulfillment_snapshot")
    def test_queue_dry_run_does_not_write_to_sqlite(self, fetch):
        fetch.return_value = snapshot("#WIT-OPEN")
        out = StringIO()
        call_command("refresh_shopify_review_queue", limit=20, stdout=out)
        self.assertEqual(fetch.call_count, 1)
        self.assertFalse(
            ShopifyFulfillmentSnapshot.objects.filter(order=self.open).exists()
        )
        self.assertIn("DRY RUN", out.getvalue())

    @patch("shopify_staging.management.commands.refresh_shopify_review_queue.get_fulfillment_snapshot")
    def test_queue_save_reclassifies_a_fulfilled_order(self, fetch):
        fetch.return_value = snapshot(
            "#WIT-OPEN", status="FULFILLED", records=1, tracking=1
        )
        call_command(
            "refresh_shopify_review_queue", limit=20, save=True,
            stdout=StringIO(),
        )
        self.open.refresh_from_db()
        self.assertEqual(self.open.fulfillment_status, "FULFILLED")
        self.assertEqual(
            ShopifyFulfillmentSnapshot.objects.get(order=self.open).tracking_count, 1
        )
        self.client.force_login(self.staff)
        response = self.client.get(reverse("routing:dashboard"))
        self.assertEqual(list(response.context["review_candidates"]), [])

    @patch("shopify_staging.management.commands.refresh_shopify_review_queue.get_fulfillment_snapshot")
    def test_queue_refuses_mismatched_shopify_order(self, fetch):
        fetch.return_value = snapshot("#NOT-THE-ORDER")
        call_command(
            "refresh_shopify_review_queue", limit=20, save=True,
            stdout=StringIO(),
        )
        self.open.refresh_from_db()
        self.assertEqual(self.open.fulfillment_status, "UNFULFILLED")
        self.assertFalse(
            ShopifyFulfillmentSnapshot.objects.filter(order=self.open).exists()
        )

    @patch("shopify_staging.management.commands.refresh_shopify_review_queue.get_fulfillment_snapshot")
    def test_queue_connection_failure_does_not_modify_database(self, fetch):
        fetch.side_effect = ShopifyFulfillmentReadError("Simulated timeout")
        call_command(
            "refresh_shopify_review_queue", limit=20, save=True,
            stdout=StringIO(),
        )
        self.assertFalse(
            ShopifyFulfillmentSnapshot.objects.filter(order=self.open).exists()
        )

    def test_command_limits_are_validated(self):
        with self.assertRaisesMessage(Exception, "--limit"):
            call_command(
                "refresh_shopify_review_queue", limit=0, stdout=StringIO()
            )
