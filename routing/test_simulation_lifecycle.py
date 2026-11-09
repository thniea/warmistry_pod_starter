"""Safe synthetic-only lifecycle tests, never transport or Shopify writes."""
from io import StringIO
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from pod.models import CustomerOrder, FulfillmentOrder, EmailLog, ShipmentTracking
from routing.models import ProviderRouteEvent, ProviderDispatchAttempt
from routing.simulation_lifecycle import (
    advance_demo_fulfillment, available_demo_events,
)
from routing.services import RoutingError


class SyntheticLifecycleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_superuser(
            username="sim-lifecycle", email="sim@example.test",
            password="SyntheticOnlyPass!",
        )
        cls.non_staff = get_user_model().objects.create_user(
            username="sim-guest", password="SyntheticOnlyPass!"
        )
        call_command("demo_full_flow", run=True, stdout=StringIO())
        cls.order = CustomerOrder.objects.get(order_number="DEMO-ROUTE-001")
        cls.fulfillment_id = FulfillmentOrder.objects.get(order=cls.order).pk

    def move(self, event):
        return advance_demo_fulfillment(
            self.fulfillment_id, event, self.staff
        )

    def status(self):
        return FulfillmentOrder.objects.get(pk=self.fulfillment_id).production_status

    def test_full_accept_produce_ship_never_calls_api(self):
        with patch("requests.post") as post, patch("requests.get") as get:
            a = self.move("ACCEPT")
            self.assertEqual(a["previous"], "SIMULATED")
            self.assertEqual(a["status"], "SIM_ACCEPTED")
            b = self.move("START_PRODUCTION")
            self.assertEqual(b["status"], "SIM_PRODUCING")
            c = self.move("MARK_SHIPPED")
            self.assertEqual(c["status"], "SIM_SHIPPED")
            post.assert_not_called()
            get.assert_not_called()
        self.assertEqual(self.status(), "SIM_SHIPPED")
        shipment = ShipmentTracking.objects.get(fulfillment_id=self.fulfillment_id)
        self.assertTrue(shipment.tracking_code.startswith("SIM-TRACK-"))
        self.assertEqual(shipment.validation_status, "Simulated_Shipped")
        self.assertEqual(EmailLog.objects.filter(order=self.order).count(), 1)
        self.assertIsNone(EmailLog.objects.get(order=self.order).sent_at)
        self.assertEqual(ProviderDispatchAttempt.objects.filter(order=self.order).count(), 1)
        self.assertEqual(
            ProviderRouteEvent.objects.filter(
                route__item__order=self.order,
                event_type__startswith="SIMULATED_",
            ).count(), 10
        )

    def test_duplicate_event_not_written(self):
        self.move("ACCEPT")
        before = ProviderRouteEvent.objects.filter(
            route__item__order=self.order
        ).count()
        with self.assertRaises(RoutingError):
            self.move("ACCEPT")
        self.assertEqual(
            ProviderRouteEvent.objects.filter(route__item__order=self.order).count(),
            before
        )
        self.assertEqual(self.status(), "SIM_ACCEPTED")

    def test_cancel_from_simulated_is_terminal(self):
        self.move("CANCEL")
        self.assertEqual(self.status(), "SIM_CANCELLED")
        with self.assertRaises(RoutingError):
            self.move("START_PRODUCTION")
        self.assertEqual(ShipmentTracking.objects.get(
            fulfillment_id=self.fulfillment_id
        ).validation_status, "Simulated_Not_Validated")

    def test_cancel_after_accept_but_not_after_start(self):
        self.move("ACCEPT")
        self.move("CANCEL")
        self.assertEqual(self.status(), "SIM_CANCELLED")

    def test_cannot_cancel_after_production_started(self):
        self.move("ACCEPT")
        self.move("START_PRODUCTION")
        with self.assertRaises(RoutingError):
            self.move("CANCEL")
        self.assertEqual(self.status(), "SIM_PRODUCING")

    def test_nonstaff_cannot_change_status(self):
        with self.assertRaises(RoutingError):
            advance_demo_fulfillment(
                self.fulfillment_id, "ACCEPT", self.non_staff
            )
        self.assertEqual(self.status(), "SIMULATED")

    def test_real_shopify_link_blocks_lifecycle(self):
        self.order.shopify_order_gid = "gid://shopify/Order/FAKE"
        self.order.save(update_fields=["shopify_order_gid"])
        with self.assertRaises(RoutingError):
            self.move("ACCEPT")
        self.assertEqual(self.status(), "SIMULATED")

    def test_non_simulated_fulfillment_code_blocks(self):
        obj = FulfillmentOrder.objects.get(pk=self.fulfillment_id)
        obj.code = "REAL-ORDER-FAKE"
        obj.save(update_fields=["code"])
        with self.assertRaises(RoutingError):
            self.move("ACCEPT")
        self.assertEqual(self.status(), "SIMULATED")

    def test_missing_simulation_attempt_blocks(self):
        ProviderDispatchAttempt.objects.filter(
            fulfillment_id=self.fulfillment_id
        ).delete()
        with self.assertRaises(RoutingError):
            self.move("ACCEPT")
        self.assertEqual(self.status(), "SIMULATED")

    def test_shipping_requires_synthetic_tracking(self):
        self.move("ACCEPT")
        self.move("START_PRODUCTION")
        tracking = ShipmentTracking.objects.get(fulfillment_id=self.fulfillment_id)
        tracking.tracking_code = "REAL-TRACK-SHOULD-BLOCK"
        tracking.save(update_fields=["tracking_code"])
        with self.assertRaises(RoutingError):
            self.move("MARK_SHIPPED")
        self.assertEqual(self.status(), "SIM_PRODUCING")

    def test_invalid_event_fails_closed(self):
        with self.assertRaises(RoutingError):
            self.move("DROP_DATABASE")
        self.assertEqual(self.status(), "SIMULATED")

    def test_staff_ui_get_post_and_reject_duplicate(self):
        url = reverse("routing:demo_lifecycle")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SIMULATED")
        self.assertNotContains(response, "sim@example.test")
        with patch("requests.post") as post:
            self.client.post(url, {
                "fulfillment_id": str(self.fulfillment_id),
                "event": "ACCEPT",
            })
            post.assert_not_called()
        self.assertEqual(self.status(), "SIM_ACCEPTED")
        self.client.post(url, {
            "fulfillment_id": str(self.fulfillment_id),
            "event": "ACCEPT",
        })
        self.assertEqual(self.status(), "SIM_ACCEPTED")
        self.assertEqual(
            ProviderRouteEvent.objects.filter(
                route__item__order=self.order, event_type="SIMULATED_ACCEPT"
            ).count(), 2
        )

    def test_event_catalog_matches_state_machine(self):
        self.assertEqual(
            [x["code"] for x in available_demo_events("SIMULATED")],
            ["ACCEPT", "CANCEL"]
        )
        self.assertEqual(available_demo_events("SIM_SHIPPED"), [])
