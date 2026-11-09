"""Staff operations UI regression: search, evidence, pagination and isolation."""
import csv
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from pod.models import Workshop, CustomerOrder, FulfillmentOrder
from routing.operations import build_operations_dashboard, write_operations_csv
from routing.models import ProviderProductMapping, ProviderDispatchAttempt
from shopify_staging.models import (
    ShopifyOrderStaging, ShopifyLineStaging, ShopifyFulfillmentSnapshot,
)


class OperationsDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="operations-staff", password="OnlyTest42!", is_staff=True,
        )
        cls.guest = get_user_model().objects.create_user(
            username="operations-guest", password="OnlyTest42!",
        )
        cls.fulfilled = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/420",
            order_name="#WIT-420", financial_status="PAID",
            fulfillment_status="FULFILLED",
        )
        cls.open = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/421",
            order_name="#WIT-421", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.conflicting = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/422",
            order_name="#WIT-422", financial_status="PAID",
            fulfillment_status="FULFILLED",
        )
        ShopifyLineStaging.objects.create(
            shopify_line_gid="gid://shopify/LineItem/421",
            order=cls.open, product_title="Synthetic ornament", quantity=1,
            fulfilled_sku="HEART-TEST", shopify_sku="SHOPIFY-SKU",
            variant_title="Glass / Heart / 3x3",
            design_url="https://private.example.test/artwork/SECRET.png",
        )
        ShopifyFulfillmentSnapshot.objects.create(
            order=cls.conflicting, financial_status="PAID",
            fulfillment_status="UNFULFILLED", fulfillment_count=0,
            tracking_count=0,
            fulfillment_order_access="ACCESSIBLE_PARTIAL_SCOPE",
        )
        cls.printify = Workshop.objects.create(code="PRINTIFY", name="Printify")
        ProviderProductMapping.objects.create(
            source_sku="HEART-TEST", source_variant="Glass / Heart / 3x3",
            provider=cls.printify, catalog_item_id="2769", variant_id="407765",
            print_provider_id="39", print_area_key="", is_verified=False,
            is_active=False,
        )

    def test_scope_counts_and_fail_closed_priority(self):
        report = build_operations_dashboard()
        self.assertEqual(report["scope"], 3)
        self.assertEqual(report["blocked"], 2)
        self.assertEqual(report["missing_snapshot"], 1)
        self.assertFalse(report["send_enabled"])
        rows = {r["name"]: r for r in report["rows"]}
        self.assertEqual(rows["#WIT-420"]["state"], "FULFILLED_STAGING")
        self.assertEqual(rows["#WIT-422"]["state"], "FULFILLED_STAGING")
        self.assertEqual(rows["#WIT-421"]["state"], "NO_SNAPSHOT")
        self.assertEqual(rows["#WIT-421"]["mapped_lines"], 1)
        self.assertEqual(rows["#WIT-421"]["locally_verified_mapping_lines"], 0)

    def test_positive_snapshot_highest_priority(self):
        ShopifyFulfillmentSnapshot.objects.create(
            order=self.fulfilled, financial_status="PAID",
            fulfillment_status="FULFILLED", fulfillment_count=1,
            tracking_count=1, fulfillment_order_access="UNAVAILABLE",
        )
        rows = {r["name"]: r for r in build_operations_dashboard()["rows"]}
        self.assertEqual(rows["#WIT-420"]["state"], "FULFILLED")
        self.assertEqual(rows["#WIT-422"]["state"], "FULFILLED_STAGING")

    def test_search_filter_no_guessing(self):
        self.assertEqual(build_operations_dashboard({"state": "NO_SNAPSHOT"})["matching"], 1)
        self.assertEqual(build_operations_dashboard({"q": "heart-test"})["matching"], 1)
        self.assertEqual(build_operations_dashboard({"q": "glass / heart"})["matching"], 1)
        self.assertEqual(build_operations_dashboard({"q": "WIT-42"})["matching"], 3)
        self.assertEqual(build_operations_dashboard({"state": "BAD"})["state"], "ALL")

    def test_stale_snapshot(self):
        snap = ShopifyFulfillmentSnapshot.objects.create(
            order=self.open, financial_status="PAID",
            fulfillment_status="UNFULFILLED", fulfillment_count=0,
            tracking_count=0,
        )
        ShopifyFulfillmentSnapshot.objects.filter(pk=snap.pk).update(
            checked_at=timezone.now() - timedelta(hours=2)
        )
        report = build_operations_dashboard({"state": "STALE"})
        self.assertEqual(report["matching"], 1)
        self.assertEqual(report["rows"][0]["name"], "#WIT-421")

    def test_page_csv_only_current_page(self):
        for i in range(26):
            ShopifyOrderStaging.objects.create(
                shopify_order_gid=f"gid://shopify/Order/{500 + i}",
                order_name=f"#PAGE-{i:02d}", financial_status="PAID",
                fulfillment_status="UNFULFILLED",
            )
        page1 = build_operations_dashboard({"state": "NO_SNAPSHOT"})
        self.assertEqual(page1["matching"], 27)
        self.assertEqual(len(page1["rows"]), 25)
        self.assertTrue(page1["page"].has_next())
        page2 = build_operations_dashboard({"state": "NO_SNAPSHOT", "page": "2"})
        self.assertEqual(len(page2["rows"]), 2)
        text = StringIO()
        write_operations_csv(page1, text)
        self.assertEqual(len(list(csv.reader(StringIO(text.getvalue())))), 26)

    def test_staff_get_only_no_network_no_pii(self):
        dashboard = reverse("routing:dashboard")
        export = reverse("routing:operations_csv")
        self.assertEqual(self.client.get(dashboard).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(dashboard).status_code, 302)
        self.assertEqual(self.client.get(export).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.get") as get, patch("requests.post") as post:
            page = self.client.get(dashboard)
            csv_out = self.client.get(export + "?state=NO_SNAPSHOT")
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Operations Dashboard")
        self.assertContains(page, "Đối soát và xác minh")
        self.assertContains(page, "#WIT-421")
        self.assertNotContains(page, "private.example.test")
        self.assertNotIn(b"private.example.test", csv_out.content)
        self.assertEqual(self.client.post(dashboard).status_code, 405)
        self.assertEqual(self.client.post(export).status_code, 405)
        self.assertFalse(FulfillmentOrder.objects.exists())
        self.assertFalse(ProviderDispatchAttempt.objects.exists())

    def test_csv_formula_escape(self):
        self.open.order_name = "=HYPERLINK('malicious')"
        self.open.save(update_fields=["order_name"])
        text = StringIO()
        write_operations_csv(build_operations_dashboard(), text)
        self.assertIn("'=HYPERLINK", text.getvalue())
        self.assertNotIn("private.example.test", text.getvalue())

    def test_demo_isolated(self):
        call_command("demo_full_flow", stdout=StringIO())
        report = build_operations_dashboard()
        self.assertEqual(report["scope"], 3)
        self.assertEqual([entry["number"] for entry in report["demo"]],
                         ["DEMO-ROUTE-001"])
        self.assertFalse(report["send_enabled"])
        self.assertEqual(CustomerOrder.objects.filter(
            order_number="DEMO-ROUTE-001").count(), 1)

    def test_invalid_page_long_query_bounded(self):
        result = build_operations_dashboard({"page": "bad", "q": "a"*300})
        self.assertLessEqual(len(result["q"]), 80)
        self.assertEqual(result["page"].number, 1)
        self.assertEqual(result["sample_limit"], 500)
