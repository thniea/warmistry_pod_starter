"""No-network two-line pilot owner review and idempotency safety tests."""
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from pod.models import Workshop, FulfillmentOrder
from routing.models import (
    PilotDispatchIntent, PilotDispatchReservation, ProviderDispatchAttempt,
    ProviderProductMapping, ProviderManualVerification,
)
from routing.pilot_control import (
    PilotGateError, request_pilot_review, review_pilot_offline,
    reserve_pilot_offline, revoke_pilot, pilot_status,
)
from routing.staging_routing import (
    record_teeinblue_assigned_provider, save_staging_routing_draft,
)
from routing.manual_review import record_verification
from shopify_staging.models import (
    ShopifyOrderStaging, ShopifyLineStaging, ShopifyFulfillmentSnapshot,
)


class PilotWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="pilot-staff", password="DemoOnly!", is_staff=True)
        cls.owner = get_user_model().objects.create_superuser(
            username="pilot-owner", email="owner@example.test", password="DemoOnly!")
        cls.guest = get_user_model().objects.create_user(
            username="pilot-guest", password="DemoOnly!")
        cls.provider = Workshop.objects.create(code="PRINTIFY", name="Printify")
        cls.mapping = ProviderProductMapping.objects.create(
            source_sku="16301", source_variant="Heart Glass / Glass / 3x3",
            provider=cls.provider, catalog_item_id="2769", variant_id="407765",
            print_provider_id="39", print_area_key="front",
            is_active=True, is_verified=True,
        )
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/3301",
            order_name="#TEST3301", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/3301",
            product_title="Synthetic Ornament", quantity=1,
            fulfilled_sku="16301", variant_title="Heart Glass / Glass / 3x3",
            design_url="https://example.test/SECRET.png",
        )

    def source(self, line=None):
        line = line or self.line
        record_teeinblue_assigned_provider(
            line_id=line.pk, provider_code="PRINTIFY",
            source_reference="PRODUCT-BASE-16301",
            actor=self.staff, confirmed=True,
        )
        save_staging_routing_draft(
            line_id=line.pk, mode="ORIGINAL", selected_provider="",
            reason="", actor=self.staff, confirmed=True,
        )

    def snapshot_and_verify(self, line=None):
        line = line or self.line
        ShopifyFulfillmentSnapshot.objects.create(
            order=line.order, financial_status="PAID",
            fulfillment_status="UNFULFILLED", fulfillment_count=0,
            tracking_count=0, fulfillment_order_access="ACCESSIBLE_PARTIAL_SCOPE",
        )
        record_verification(
            line=line, original_provider="PRINTIFY",
            requested_provider="PRINTIFY",
            source_state=ProviderManualVerification.NOT_SENT,
            evidence_reference="Checked Teeinblue manually, not sent",
            reviewer=self.staff, explicit_confirmation=True,
        )

    def request(self, line=None, actor=None):
        return request_pilot_review(
            line_id=(line or self.line).pk, actor=actor or self.staff,
            rationale="Kiểm thử điều phối có kiểm soát",
            confirmed=True,
        )

    def test_two_person_offline_reservation_idempotent(self):
        self.source()
        self.snapshot_and_verify()
        intent = self.request()
        with self.assertRaises(PilotGateError):
            review_pilot_offline(intent_id=intent.pk, actor=self.staff, confirmed=True)
        review_pilot_offline(intent_id=intent.pk, actor=self.owner, confirmed=True)
        one, first = reserve_pilot_offline(intent_id=intent.pk, actor=self.owner, confirmed=True)
        two, second = reserve_pilot_offline(intent_id=intent.pk, actor=self.owner, confirmed=True)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(one.pk, two.pk)
        self.assertEqual(PilotDispatchReservation.objects.count(), 1)
        self.assertFalse(pilot_status(self.line)["can_send"])
        self.assertFalse(FulfillmentOrder.objects.exists())
        self.assertFalse(ProviderDispatchAttempt.objects.exists())

    def test_request_requires_source_and_never_allows_fulfilled(self):
        with self.assertRaises(PilotGateError):
            self.request()
        self.source()
        self.order.fulfillment_status = "FULFILLED"
        self.order.save(update_fields=["fulfillment_status"])
        with self.assertRaises(PilotGateError):
            self.request()

    def test_no_snapshot_prevents_offline_owner_review(self):
        self.source()
        intent = self.request()
        with self.assertRaises(PilotGateError):
            review_pilot_offline(intent_id=intent.pk, actor=self.owner, confirmed=True)

    def test_mapping_change_invalidates_review(self):
        self.source()
        self.snapshot_and_verify()
        intent = self.request()
        self.mapping.variant_id = "DIFFERENT"
        self.mapping.save(update_fields=["variant_id"])
        with self.assertRaises(PilotGateError):
            review_pilot_offline(intent_id=intent.pk, actor=self.owner, confirmed=True)

    def test_fulfilled_snapshot_after_review_blocks_reservation(self):
        self.source()
        self.snapshot_and_verify()
        intent = self.request()
        review_pilot_offline(intent_id=intent.pk, actor=self.owner, confirmed=True)
        snap = ShopifyFulfillmentSnapshot.objects.get(order=self.order)
        snap.fulfillment_status = "FULFILLED"
        snap.fulfillment_count = 1
        snap.save()
        with self.assertRaises(PilotGateError):
            reserve_pilot_offline(intent_id=intent.pk, actor=self.owner, confirmed=True)

    def test_lifetime_max_two_including_revoked(self):
        self.source()
        first = self.request()
        with self.assertRaises(PilotGateError):
            self.request()
        for i in (2, 3):
            order = ShopifyOrderStaging.objects.create(
                shopify_order_gid=f"gid://shopify/Order/33{i:02d}",
                order_name=f"#TEST33{i:02d}",
            )
            line = ShopifyLineStaging.objects.create(
                order=order, shopify_line_gid=f"gid://shopify/LineItem/33{i:02d}",
                product_title="Another", quantity=1,
                fulfilled_sku="16301", variant_title="Heart Glass / Glass / 3x3",
            )
            self.source(line)
            if i == 2:
                self.request(line)
                revoke_pilot(intent_id=first.pk, actor=self.owner)
            else:
                with self.assertRaises(PilotGateError):
                    self.request(line)
        self.assertEqual(PilotDispatchIntent.objects.count(), 2)
        self.assertEqual(
            set(PilotDispatchIntent.objects.values_list("slot_number", flat=True)),
            {1, 2},
        )

    def test_staff_ui_no_network_no_sensitive_artwork(self):
        self.source()
        self.snapshot_and_verify()
        url = reverse("routing:pilot_review", args=[self.order.pk, self.line.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.post") as post, patch("requests.get") as get:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            posted = self.client.post(url, {
                "action": "request",
                "rationale": "Đơn thử nghiệm hai người rà soát",
                "confirmed_request": "on",
            }, follow=True)
            get.assert_not_called()
            post.assert_not_called()
        self.assertContains(posted, "HARD DISABLED")
        self.assertNotContains(posted, "SECRET.png")
        self.assertNotContains(posted, "gid://shopify")
        self.client.post(url, {"action": "review", "confirmed_review": "on"})
        self.assertEqual(PilotDispatchIntent.objects.get(line=self.line).status, "REQUESTED")
        self.client.force_login(self.owner)
        self.client.post(url, {"action": "review", "confirmed_review": "on"})
        self.assertEqual(PilotDispatchIntent.objects.get(line=self.line).status, "REVIEWED_OFFLINE")
        self.client.post(url, {"action": "reserve", "confirmed_reserve": "on"})
        self.assertEqual(PilotDispatchReservation.objects.count(), 1)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        self.assertEqual(strict.post(url, {"action": "revoke"}).status_code, 403)


    def test_staff_pilot_center_and_offline_cli_do_not_mutate_data(self):
        from io import StringIO
        from django.core.management import call_command
        url = reverse("routing:pilot_center")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.get") as get, patch("requests.post") as post:
            page = self.client.get(url)
            output = StringIO()
            call_command("pilot_audit", stdout=output)
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Controlled Pilot")
        self.assertContains(page, "0/2")
        self.assertIn("LIVE SEND DISABLED", output.getvalue())
        self.assertFalse(PilotDispatchIntent.objects.exists())
