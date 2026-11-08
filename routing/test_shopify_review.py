"""Shopify-only fulfillment inspection and manual staff controls.

No real API calls in the test suite; no personal data or provider orders used.
"""
from datetime import timedelta
from io import StringIO
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from shopify_staging.fulfillment_api import get_fulfillment_snapshot
from shopify_staging.models import (
    ShopifyOrderStaging, ShopifyLineStaging, ShopifyFulfillmentSnapshot,
)
from routing.manual_review import record_verification, ProviderManualReviewError
from routing.models import ProviderManualVerification
from pod.models import CustomerOrder, FulfillmentOrder


class ShopifyFulfillmentReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_superuser(
            "fulfillment-staff", "staff@example.test", "TestPass43!"
        )
        cls.stage = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/987654",
            order_name="#WIT9998",
            financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            shopify_line_gid="gid://shopify/LineItem/987654",
            order=cls.stage,
            product_title="Synthetic Test Product",
            quantity=1,
            fulfilled_sku="SYNTHETIC-SKU",
        )

    def make_snapshot(self, status="UNFULFILLED", count=0, fo=None):
        return ShopifyFulfillmentSnapshot.objects.create(
            order=self.stage,
            financial_status="PAID",
            fulfillment_status=status,
            fulfillment_count=count,
            tracking_count=0,
            fulfillment_order_access="ACCESSIBLE_PARTIAL_SCOPE",
            fulfillment_orders=fo or [],
            fulfillment_statuses=[],
        )

    @patch("shopify_staging.fulfillment_api.requests.post")
    def test_shopify_fulfillments_can_be_read_without_fo_access(self, post):
        responses = [
            {"access_token": "FAKE-TOKEN"},
            {"data": {"order": {
                "id": self.stage.shopify_order_gid,
                "name": "#WIT9998",
                "displayFinancialStatus": "PAID",
                "displayFulfillmentStatus": "UNFULFILLED",
                "fulfillments": [],
            }}},
            {"errors": [{"message": "Access denied for fulfillmentOrders"}]},
        ]
        post.side_effect = [
            Mock(status_code=200, ok=True, json=Mock(return_value=payload))
            for payload in responses
        ]
        with patch.dict("os.environ", {
            "SHOPIFY_SHOP": "test-store.myshopify.com",
            "SHOPIFY_CLIENT_ID": "FAKE-ID",
            "SHOPIFY_CLIENT_SECRET": "FAKE-SECRET",
            "SHOPIFY_API_VERSION": "2026-10",
        }):
            state = get_fulfillment_snapshot(self.stage.shopify_order_gid)
        self.assertEqual(state["fulfillment_status"], "UNFULFILLED")
        self.assertEqual(state["fulfillment_order_access"], "UNAVAILABLE")
        self.assertEqual(state["tracking_count"], 0)
        self.assertEqual(post.call_count, 3)
        self.assertNotIn("email", str(post.call_args_list).lower())

    @patch("shopify_staging.management.commands.inspect_shopify_fulfillment.get_fulfillment_snapshot")
    def test_command_save_stores_no_pii_snapshot(self, fetch):
        fetch.return_value = {
            "name": "#WIT9998",
            "financial_status": "PAID",
            "fulfillment_status": "UNFULFILLED",
            "fulfillment_count": 0,
            "tracking_count": 0,
            "fulfillment_statuses": [],
            "fulfillment_order_access": "ACCESSIBLE_PARTIAL_SCOPE",
            "fulfillment_orders": [
                {"status": "OPEN", "request_status": "UNSUBMITTED", "location": "Unknown"}
            ],
        }
        call_command("inspect_shopify_fulfillment", order="WIT9998", stdout=StringIO())
        self.assertFalse(ShopifyFulfillmentSnapshot.objects.filter(order=self.stage).exists())
        call_command("inspect_shopify_fulfillment", order="WIT9998", save=True, stdout=StringIO())
        saved = ShopifyFulfillmentSnapshot.objects.get(order=self.stage)
        self.assertEqual(saved.fulfillment_count, 0)
        self.assertEqual(saved.fulfillment_orders[0]["request_status"], "UNSUBMITTED")
        self.assertNotIn("customer", str(saved.__dict__).lower())

    def test_manual_verification_requires_snapshot(self):
        with self.assertRaises(ProviderManualReviewError):
            record_verification(
                line=self.line, original_provider="PRINTIFY",
                requested_provider="DREAMSHIP", source_state="NOT_SENT",
                evidence_reference="Verified Teeinblue with operator", reviewer=self.staff,
                explicit_confirmation=True,
            )

    def test_manual_verification_is_append_only(self):
        self.make_snapshot()
        for state in ("NOT_SENT", "CANCELLED_CONFIRMED"):
            record_verification(
                line=self.line, original_provider="PRINTIFY",
                requested_provider="DREAMSHIP", source_state=state,
                evidence_reference="Checked source provider dashboard in person",
                reviewer=self.staff, explicit_confirmation=True,
            )
        self.assertEqual(ProviderManualVerification.objects.filter(line=self.line).count(), 2)
        self.assertEqual(
            self.line.manual_verifications.first().source_state, "CANCELLED_CONFIRMED"
        )

    def test_manual_review_requires_explicit_confirm(self):
        self.make_snapshot()
        with self.assertRaises(ProviderManualReviewError):
            record_verification(
                line=self.line, original_provider="PRINTIFY",
                requested_provider="DREAMSHIP", source_state="NOT_SENT",
                evidence_reference="Checked original order directly", reviewer=self.staff,
                explicit_confirmation=False,
            )

    def test_staging_fulfilled_cannot_be_overridden_by_older_snapshot(self):
        self.make_snapshot(status="UNFULFILLED", count=0)
        self.stage.fulfillment_status = "FULFILLED"
        self.stage.save(update_fields=["fulfillment_status"])
        with self.assertRaises(ProviderManualReviewError):
            record_verification(
                line=self.line, original_provider="PRINTIFY",
                requested_provider="DREAMSHIP", source_state="NOT_SENT",
                evidence_reference="Synthetic safe confirmation must fail",
                reviewer=self.staff, explicit_confirmation=True,
            )

    def test_shopify_fulfilled_cannot_be_marked_not_sent(self):
        self.make_snapshot(status="FULFILLED", count=1)
        with self.assertRaises(ProviderManualReviewError):
            record_verification(
                line=self.line, original_provider="PRINTIFY",
                requested_provider="DREAMSHIP", source_state="NOT_SENT",
                evidence_reference="Checked original order directly", reviewer=self.staff,
                explicit_confirmation=True,
            )

    def test_shopify_submitted_request_blocks_not_sent_confirmation(self):
        self.make_snapshot(
            fo=[{"status": "IN_PROGRESS", "request_status": "ACCEPTED", "location": "Provider"}]
        )
        with self.assertRaises(ProviderManualReviewError):
            record_verification(
                line=self.line, original_provider="PRINTIFY",
                requested_provider="DREAMSHIP", source_state="NOT_SENT",
                evidence_reference="Checked original provider order", reviewer=self.staff,
                explicit_confirmation=True,
            )

    def test_staff_can_record_already_sent_without_snapshot(self):
        record_verification(
            line=self.line, original_provider="PRINTIFY",
            requested_provider="DREAMSHIP", source_state="ALREADY_SENT",
            evidence_reference="Original provider reports order already submitted",
            reviewer=self.staff, explicit_confirmation=True,
        )
        self.assertEqual(self.line.manual_verifications.count(), 1)

    def test_stale_shopify_snapshot_blocks_positive_confirmation(self):
        snap = self.make_snapshot()
        ShopifyFulfillmentSnapshot.objects.filter(pk=snap.pk).update(
            checked_at=timezone.now() - timedelta(hours=2)
        )
        with self.assertRaises(ProviderManualReviewError):
            record_verification(
                line=self.line, original_provider="PRINTIFY",
                requested_provider="DREAMSHIP", source_state="NOT_SENT",
                evidence_reference="Confirmed by staff at provider dashboard",
                reviewer=self.staff, explicit_confirmation=True,
            )

    def test_staging_ui_requires_staff_and_records_check_but_no_send(self):
        self.make_snapshot()
        url = reverse("routing:staging_review", args=[self.stage.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "#WIT9998")
        self.assertNotContains(response, "Confirm &amp; Send")
        response = self.client.post(url, data={
            "line_id": self.line.pk,
            "original_provider": "PRINTIFY",
            "requested_provider": "DREAMSHIP",
            "source_state": "NOT_SENT",
            "evidence_reference": "Checked directly on provider dashboard",
            "confirmed": "on",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ProviderManualVerification.objects.count(), 1)
        self.assertEqual(FulfillmentOrder.objects.count(), 0)
        self.assertEqual(CustomerOrder.objects.count(), 0)
