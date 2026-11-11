"""Production readiness always fails closed; synthetic local data only."""
from io import StringIO
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from pod.models import Workshop, FulfillmentOrder
from routing.models import ProviderProductMapping, ProviderManualVerification
from routing.production_readiness import build_production_readiness, connector_inventory
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging, ShopifyFulfillmentSnapshot

class ProductionFoundationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "prod-staff", password="SyntheticOnly!", is_staff=True)
        cls.guest = get_user_model().objects.create_user(
            "prod-guest", password="SyntheticOnly!")
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/6501",
            order_name="#TEST6501", financial_status="PAID",
            fulfillment_status="UNFULFILLED")
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/6501",
            product_title="Synthetic ornament", quantity=1,
            fulfilled_sku="16301", variant_title="Heart Glass / Glass / 3x3",
            design_url="https://private.example.test/SECRET.png")
        cls.provider = Workshop.objects.create(code="PRINTIFY", name="Printify")
        cls.mapping = ProviderProductMapping.objects.create(
            source_sku="16301", source_variant="Heart Glass / Glass / 3x3",
            provider=cls.provider, catalog_item_id="2769", variant_id="407765",
            print_provider_id="39", print_area_key="", is_active=False,
            is_verified=False)

    def test_operator_manual_send_is_not_order_proof(self):
        report = build_production_readiness(self.order)
        self.assertTrue(report["teeinblue_manual_send_reported"])
        self.assertFalse(report["manual_send_proves_not_sent"])
        self.assertFalse(report["dispatch_authorized"])
        self.assertFalse(report["can_approve"])
        codes = {g["code"] for g in report["blockers"]}
        self.assertIn("DISPATCH_OWNER", codes)
        self.assertIn("IDEMPOTENCY", codes)
        self.assertIn("SHOPIFY_EVIDENCE", codes)
        self.assertEqual(report["lines"][0]["mappings"][0]["quality"], "REVIEW")

    def test_fulfilled_snapshot_blocks_even_with_manual_evidence(self):
        ShopifyFulfillmentSnapshot.objects.create(
            order=self.order, financial_status="PAID",
            fulfillment_status="FULFILLED", fulfillment_count=1,
            tracking_count=1, fulfillment_order_access="UNAVAILABLE")
        ProviderManualVerification.objects.create(
            line=self.line, original_provider="PRINTIFY",
            requested_provider="DREAMSHIP",
            source_state=ProviderManualVerification.CANCELLED,
            evidence_reference="Synthetic signed note, not external proof",
            verified_by=self.staff)
        self.mapping.is_verified=True
        self.mapping.is_active=True
        self.mapping.print_area_key="front"
        self.mapping.save()
        report=build_production_readiness(self.order)
        self.assertEqual(report["state"], "FULFILLED")
        self.assertEqual(report["blockers"][0]["code"], "ALREADY_FULFILLED")
        self.assertEqual(report["lines"][0]["mappings"][0]["quality"], "LOCAL_COMPLETE")
        self.assertFalse(report["lines"][0]["source_cancellation_api_verified"])
        self.assertFalse(report["dispatch_authorized"])

    def test_local_credentials_presence_only_never_leaks_tokens(self):
        with patch.dict("os.environ", {
            "PRINTIFY_API_TOKEN":"SECRET_PFY",
            "DREAMSHIP_API_KEY":"SECRET_DREAM",
            "PRINTWAY_ACCESS_TOKEN":"SECRET_PWAY",
            "TEEINBLUE_API_KEY":"SECRET_TEE",
            "TEEINBLUE_ORDER_GET_URL_TEMPLATE":"https://api.teeinblue.com/openapi/v1/orders/{order_id}",
            "SHOPIFY_SHOP":"example.myshopify.com",
            "SHOPIFY_CLIENT_ID":"LOCAL_ID",
            "SHOPIFY_CLIENT_SECRET":"SECRET_SHOP",
        }):
            inventory=connector_inventory()
            self.assertEqual(len(inventory), 5)
            self.assertTrue(all(x["configured_locally"] for x in inventory))
            self.assertTrue(all(not x["authenticated"] for x in inventory))
            out=StringIO()
            call_command("production_readiness",stdout=out)
            self.assertNotIn("SECRET_",out.getvalue())
            self.assertIn("LIVE_WRITES_BLOCKED",out.getvalue())

    def test_staff_get_only_no_external_calls_or_pii(self):
        url=reverse("routing:production_readiness",args=[self.order.pk])
        self.assertEqual(self.client.get(url).status_code,302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code,302)
        self.client.force_login(self.staff)
        with patch("requests.get") as get, patch("requests.post") as post:
            response=self.client.get(url)
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(response.status_code,200)
        self.assertContains(response,"LIVE SEND LOCKED")
        self.assertNotContains(response,"SECRET.png")
        self.assertNotContains(response,"gid://shopify")
        self.assertEqual(self.client.post(url).status_code,405)
        self.assertFalse(FulfillmentOrder.objects.exists())

    def test_local_command_order_scope_and_navigation(self):
        self.client.force_login(self.staff)
        response=self.client.get(reverse("routing:artwork_review",args=[self.order.pk]))
        self.assertContains(response,reverse("routing:production_readiness",args=[self.order.pk]))
        with patch("requests.get") as get, patch("requests.post") as post:
            out=StringIO()
            call_command("production_readiness",order_id=self.order.pk,stdout=out)
            get.assert_not_called()
            post.assert_not_called()
        self.assertIn("DISPATCH_OWNER",out.getvalue())
        self.assertNotIn("private.example.test",out.getvalue())
