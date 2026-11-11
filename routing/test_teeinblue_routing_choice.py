"""Original vs override routing: local metadata only, absolutely no provider writes."""
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse
from pod.models import Workshop, FulfillmentOrder
from shopify_staging.models import (
    ShopifyOrderStaging, ShopifyLineStaging, ShopifyFulfillmentSnapshot,
)
from routing.models import (
    TeeinblueProviderAssignment, StagingRoutingPlan, StagingRoutingEvent,
    ProviderProductMapping, ProviderDispatchAttempt, ProviderManualVerification,
)
from routing.staging_routing import (
    StagingRoutingError, record_teeinblue_assigned_provider,
    save_staging_routing_draft, evaluate_staging_routing_line,
)
from routing.manual_review import record_verification
from routing.shopify_mapping_preview import preview_staged_order
from routing.artwork_routing_review import build_artwork_routing_review
from routing.production_readiness import build_production_readiness


class TeeinblueOriginalOverrideTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "route-staff", password="SyntheticOnly!", is_staff=True
        )
        cls.guest = get_user_model().objects.create_user(
            "route-guest", password="SyntheticOnly!"
        )
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/16031", order_name="#TEST16031",
            financial_status="PAID", fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/16031",
            product_title="Synthetic Ornament", quantity=1,
            fulfilled_sku="16301", variant_title="Heart Glass / Glass / 3x3",
            design_url="https://example.test/SECRET-ARTWORK.png",
        )
        cls.second = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/16032",
            product_title="Second", quantity=1,
            fulfilled_sku="16301", variant_title="Heart Glass / Glass / 3x3",
        )
        cls.printify = Workshop.objects.create(code="PRINTIFY", name="Printify")
        cls.dreamship = Workshop.objects.create(code="DREAMSHIP", name="Dreamship")
        cls.printway = Workshop.objects.create(code="PRINTWAY", name="Printway")
        cls.default = ProviderProductMapping.objects.create(
            source_sku="16301", source_variant="Heart Glass / Glass / 3x3",
            provider=cls.printify, catalog_item_id="2769",
            variant_id="407765", print_provider_id="39",
            print_area_key="front", is_default=True, is_verified=True,
        )
        ProviderProductMapping.objects.create(
            source_sku="16301", source_variant="Heart Glass / Glass / 3x3",
            provider=cls.dreamship, catalog_item_id="DREAM-DEMO",
            variant_id="VARIANT-DEMO", print_area_key="front", is_verified=False,
        )

    def source(self, provider="PRINTIFY", ref="PB-ORNAMENT-2026", line=None):
        return record_teeinblue_assigned_provider(
            line_id=(line or self.line).pk, provider_code=provider,
            source_reference=ref, actor=self.staff, confirmed=True,
        )

    def draft(self, mode="ORIGINAL", selected="", reason=""):
        return save_staging_routing_draft(
            line_id=self.line.pk, mode=mode, selected_provider=selected,
            reason=reason, actor=self.staff, confirmed=True,
        )

    def test_mapping_default_not_auto_assumed_teeinblue(self):
        result = evaluate_staging_routing_line(self.line)
        self.assertEqual(result["mode"], "UNASSIGNED")
        self.assertFalse(TeeinblueProviderAssignment.objects.exists())
        with self.assertRaises(StagingRoutingError):
            self.draft()

    def test_default_keep_same_provider_is_valid_and_not_sent(self):
        source, created = self.source()
        self.assertTrue(created)
        self.assertEqual(source.source_method, "STAFF_PRODUCT_BASE")
        plan = self.draft()
        self.assertEqual(plan.original_provider, "PRINTIFY")
        self.assertEqual(plan.selected_provider, "PRINTIFY")
        self.assertEqual(plan.routing_mode, "ORIGINAL")
        self.assertEqual(plan.mapping_id, self.default.pk)
        self.assertFalse(evaluate_staging_routing_line(self.line)["send_allowed"])
        self.assertFalse(FulfillmentOrder.objects.exists())
        self.assertFalse(ProviderDispatchAttempt.objects.exists())

    def test_leftover_override_field_cannot_change_original(self):
        self.source()
        plan = self.draft("ORIGINAL", "DREAMSHIP")
        self.assertEqual(plan.selected_provider, "PRINTIFY")

    def test_override_requires_other_provider_and_reason(self):
        self.source()
        with self.assertRaises(StagingRoutingError):
            self.draft("OVERRIDE", "PRINTIFY", "Need a different provider")
        with self.assertRaises(StagingRoutingError):
            self.draft("OVERRIDE", "DREAMSHIP", "short")
        plan = self.draft(
            "OVERRIDE", "DREAMSHIP", "Kiểm tra chuyển xưởng theo yêu cầu nhân viên",
        )
        self.assertEqual(plan.original_provider, "PRINTIFY")
        self.assertEqual(plan.selected_provider, "DREAMSHIP")
        self.assertEqual(plan.routing_mode, "OVERRIDE")
        self.assertEqual(plan.status, "DRAFT")
        self.assertFalse(evaluate_staging_routing_line(self.line)["live_dispatch_enabled"])

    def test_source_change_marks_previous_draft_stale(self):
        self.source()
        self.draft("OVERRIDE", "DREAMSHIP", "Đổi theo kiểm tra nghiệp vụ")
        revised, changed = self.source("PRINTWAY", "PB-ORNAMENT-NEW-2026")
        self.assertTrue(changed)
        self.assertEqual(revised.version, 2)
        self.assertEqual(StagingRoutingPlan.objects.get(line=self.line).status, "STALE")
        current = evaluate_staging_routing_line(self.line)
        self.assertEqual(current["mode"], "STALE")
        self.assertEqual(current["selected_provider"], "PRINTWAY")
        self.assertEqual(StagingRoutingEvent.objects.filter(line=self.line).count(), 3)

    def test_source_idempotent_and_assignments_per_order_line(self):
        first, fresh = self.source()
        second, repeated = self.source()
        self.assertTrue(fresh)
        self.assertFalse(repeated)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(second.version, 1)
        self.assertFalse(TeeinblueProviderAssignment.objects.filter(line=self.second).exists())
        self.source("DREAMSHIP", "PB-SECOND-2026", self.second)
        self.assertEqual(evaluate_staging_routing_line(self.line)["source_provider"], "PRINTIFY")
        self.assertEqual(evaluate_staging_routing_line(self.second)["source_provider"], "DREAMSHIP")

    def test_no_guessed_sources_untrusted_url_or_nonstaff(self):
        for reference in ("https://example.test/SECRET.png", "customer@email.test"):
            with self.assertRaises(StagingRoutingError):
                self.source(ref=reference)
        with self.assertRaises(StagingRoutingError):
            record_teeinblue_assigned_provider(
                line_id=self.line.pk, provider_code="PRINTIFY",
                source_reference="PB-ORNAMENT-2026", actor=self.guest, confirmed=True,
            )
        with self.assertRaises(StagingRoutingError):
            record_teeinblue_assigned_provider(
                line_id=self.line.pk, provider_code="PRINTIFY",
                source_reference="PB-ORNAMENT-2026", actor=self.staff, confirmed=False,
            )
        self.assertFalse(TeeinblueProviderAssignment.objects.exists())

    def test_already_fulfilled_blocks_both_route_modes(self):
        self.source()
        self.order.fulfillment_status = "FULFILLED"
        self.order.save(update_fields=["fulfillment_status"])
        with self.assertRaises(StagingRoutingError):
            self.draft()
        with self.assertRaises(StagingRoutingError):
            self.draft("OVERRIDE", "DREAMSHIP", "Do not send duplicate order")
        self.assertFalse(StagingRoutingPlan.objects.exists())

    def test_snapshot_positively_fulfilled_blocks_original(self):
        self.source()
        ShopifyFulfillmentSnapshot.objects.create(
            order=self.order, financial_status="PAID",
            fulfillment_status="FULFILLED", fulfillment_count=1,
            tracking_count=1, fulfillment_order_access="UNAVAILABLE",
        )
        with self.assertRaises(StagingRoutingError):
            self.draft()

    def test_old_staff_verification_can_record_keep_original(self):
        self.source()
        ShopifyFulfillmentSnapshot.objects.create(
            order=self.order, financial_status="PAID",
            fulfillment_status="UNFULFILLED", fulfillment_count=0,
            tracking_count=0, fulfillment_order_access="ACCESSIBLE_PARTIAL_SCOPE",
        )
        note = record_verification(
            line=self.line, original_provider="PRINTIFY",
            requested_provider="PRINTIFY",
            source_state=ProviderManualVerification.NOT_SENT,
            evidence_reference="Teeinblue Product Base and provider checked",
            reviewer=self.staff, explicit_confirmation=True,
        )
        self.assertEqual(note.original_provider, note.requested_provider)

    def test_previews_use_product_base_original_without_send(self):
        self.source()
        self.draft()
        preview = preview_staged_order(self.order)["lines"][0]
        self.assertEqual(preview["original"], "PRINTIFY")
        self.assertEqual(preview["target"], "PRINTIFY")
        self.assertEqual(preview["routing_mode"], "ORIGINAL")
        art = build_artwork_routing_review(self.order)["lines"][0]
        self.assertEqual(art["latest_source"], "PRINTIFY")
        self.assertEqual(art["routing_mode"], "ORIGINAL")
        readiness = build_production_readiness(self.order)
        self.assertEqual(readiness["lines"][0]["selected_provider"], "PRINTIFY")
        self.assertFalse(readiness["dispatch_authorized"])

    def test_staff_web_forms_private_no_api_or_fulfillments(self):
        url = reverse("routing:staging_routing_choice", args=[self.order.pk, self.line.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.get") as get, patch("requests.post") as post:
            self.assertEqual(self.client.get(url).status_code, 200)
            self.client.post(url, {
                "action": "record_source", "assigned_provider": "PRINTIFY",
                "source_reference": "PB-ORNAMENT-2026",
                "confirmed_source": "on",
            })
            self.client.post(url, {
                "action": "save_draft", "routing_mode": "ORIGINAL",
                "selected_provider": "", "confirmed_draft": "on",
            })
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(StagingRoutingPlan.objects.get(line=self.line).routing_mode, "ORIGINAL")
        self.assertFalse(ProviderDispatchAttempt.objects.exists())
        self.assertFalse(FulfillmentOrder.objects.exists())

    def test_wrong_line_and_csrf_blocked(self):
        other = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/16050", order_name="#OTHER"
        )
        self.client.force_login(self.staff)
        wrong = reverse("routing:staging_routing_choice", args=[other.pk, self.line.pk])
        self.assertEqual(self.client.get(wrong).status_code, 404)
        self.assertEqual(self.client.post(wrong, {"action": "record_source"}).status_code, 404)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        url = reverse("routing:staging_routing_choice", args=[self.order.pk, self.line.pk])
        self.assertEqual(strict.post(url, {"action": "record_source"}).status_code, 403)

    def test_legacy_reviews_link_to_choice(self):
        self.client.force_login(self.staff)
        url = reverse("routing:staging_routing_choice", args=[self.order.pk, self.line.pk])
        self.assertContains(self.client.get(
            reverse("routing:artwork_review", args=[self.order.pk])
        ), url)
        self.assertContains(self.client.get(
            reverse("routing:staging_review", args=[self.order.pk])
        ), url)
