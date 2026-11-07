from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from pod.models import (
    AllocationDecision, CustomerOrder, EmailLog, FulfillmentOrder,
    OrderItem, ShipmentTracking, Workshop, WorkshopCapability,
)
from .models import (
    ProviderDispatchAttempt, ProviderProductMapping,
    ProviderRoute, ProviderRouteEvent,
)
from .services import RoutingError, eligible_mappings, simulate_dispatch_order


class RoutingFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(
            username="routing-tester", email="tester@example.test", password="TestRoutingPass42!"
        )
        call_command("demo_full_flow", verbosity=0)
        cls.order = CustomerOrder.objects.get(order_number="DEMO-ROUTE-001")
        cls.items = list(cls.order.items.order_by("id"))
        cls.dreamship = Workshop.objects.get(code="DREAMSHIP")
        cls.printway = Workshop.objects.get(code="PRINTWAY")

    def selections(self):
        return {
            item.id: eligible_mappings(item).get(provider=self.dreamship).id
            for item in self.items
        }

    def test_grouping_tracking_and_email_are_simulated_only(self):
        result = simulate_dispatch_order(self.order.id, self.selections(), self.user)
        self.assertEqual(result["item_count"], 2)
        self.assertEqual(result["fulfillment_count"], 1)
        f = FulfillmentOrder.objects.get(order=self.order)
        self.assertEqual(f.workshop, self.dreamship)
        self.assertEqual(f.lines.count(), 2)
        self.assertEqual(f.production_status, "SIMULATED")
        self.assertTrue(f.shipment.tracking_code.startswith("SIM-TRACK-"))
        self.assertEqual(f.shipment.validation_status, "Simulated_Not_Validated")
        self.assertEqual(
            EmailLog.objects.get(order=self.order, fulfillment=f).result, "Simulated"
        )
        self.assertIsNone(EmailLog.objects.get(order=self.order).sent_at)
        self.assertEqual(ProviderDispatchAttempt.objects.filter(order=self.order).count(), 1)
        self.assertEqual(ProviderRoute.objects.filter(item__order=self.order, status="SIMULATED").count(), 2)
        self.assertEqual(ProviderRouteEvent.objects.filter(
            route__item__order=self.order
        ).count(), 4)
        self.assertEqual(AllocationDecision.objects.filter(
            item__order=self.order, status="Approved"
        ).count(), 2)

    def test_retry_cannot_double_send_or_double_log(self):
        simulate_dispatch_order(self.order.id, self.selections(), self.user)
        with self.assertRaises(RoutingError):
            simulate_dispatch_order(self.order.id, self.selections(), self.user)
        self.assertEqual(ProviderDispatchAttempt.objects.filter(order=self.order).count(), 1)
        self.assertEqual(FulfillmentOrder.objects.filter(order=self.order).count(), 1)

    def test_real_shopify_order_is_blocked(self):
        self.order.shopify_order_gid = "gid://shopify/Order/99999"
        self.order.save(update_fields=["shopify_order_gid"])
        with self.assertRaises(RoutingError):
            simulate_dispatch_order(self.order.id, self.selections(), self.user)
        self.assertFalse(FulfillmentOrder.objects.filter(order=self.order).exists())

    def test_unverified_mapping_is_blocked(self):
        bad = ProviderProductMapping.objects.get(pk=self.selections()[self.items[0].pk])
        bad.is_verified = False
        bad.save()
        with self.assertRaises(RoutingError):
            simulate_dispatch_order(self.order.pk, {
                self.items[0].pk: bad.pk,
                self.items[1].pk: self.selections()[self.items[1].pk],
            }, self.user)
        self.assertFalse(FulfillmentOrder.objects.filter(order=self.order).exists())

    def test_different_providers_split_into_two_fulfillments(self):
        item = self.items[1]
        WorkshopCapability.objects.get_or_create(
            workshop=self.printway, category=item.category
        )
        alternative = ProviderProductMapping.objects.create(
            source_sku=item.product.sku,
            source_variant="",
            provider=self.printway,
            catalog_item_id="DEMO-PRINTWAY",
            variant_id="DEMO-VARIANT",
            print_area_key="front",
            is_verified=True,
            notes="Chỉ dùng trong Unit Test",
        )
        choices = self.selections()
        choices[item.id] = alternative.id
        result = simulate_dispatch_order(self.order.id, choices, self.user)
        self.assertEqual(result["fulfillment_count"], 2)
        self.assertEqual(FulfillmentOrder.objects.filter(order=self.order).count(), 2)

    def test_dashboard_staff_only_and_post_form(self):
        url = reverse("routing:order", kwargs={"order_id": self.order.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.client.force_login(self.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Confirm &amp; Send")
        payload = {f"mapping_{key}": str(value) for key, value in self.selections().items()}
        response = self.client.post(url, data=payload, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(FulfillmentOrder.objects.filter(order=self.order).count(), 1)
        self.assertContains(response, "SIMULATED")

    def test_real_shopify_order_view_has_no_send_button(self):
        self.order.shopify_order_gid = "gid://shopify/Order/777"
        self.order.save(update_fields=["shopify_order_gid"])
        self.client.force_login(self.user)
        url = reverse("routing:order", kwargs={"order_id": self.order.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '<button type="submit">', html=False)
        response = self.client.post(
            url,
            data={f"mapping_{key}": str(value) for key, value in self.selections().items()},
        )
        self.assertRedirects(response, url)
        self.assertFalse(FulfillmentOrder.objects.filter(order=self.order).exists())
