"""Complete synthetic QA for artwork upload and fail-closed routing."""
from decimal import Decimal
from io import BytesIO, StringIO
from unittest.mock import patch

from PIL import Image
from pypdf import PdfWriter
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from pod.models import Workshop, FulfillmentOrder
from routing.artwork_file_checks import (
    ArtworkInspectionError, inspect_uploaded_artwork, MAX_BYTES,
)
from routing.routing_decision_engine import (
    build_operator_decision, build_all_provider_decisions,
)
from routing.models import ProviderProductMapping
from shopify_staging.models import (
    ShopifyOrderStaging, ShopifyLineStaging, ShopifyFulfillmentSnapshot,
)


def image_upload(width=900, height=900, fmt="PNG"):
    buffer = BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, format=fmt)
    return SimpleUploadedFile("synthetic.png", buffer.getvalue())


def pdf_upload(pages=1, encrypted=False):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=216, height=216)
    if encrypted:
        writer.encrypt("synthetic")
    buffer = BytesIO()
    writer.write(buffer)
    return SimpleUploadedFile("synthetic.pdf", buffer.getvalue())


class CoreArtworkRoutingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            username="preflight-staff", password="SyntheticOnly!", is_staff=True
        )
        cls.guest = get_user_model().objects.create_user(
            username="preflight-guest", password="SyntheticOnly!"
        )
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/801",
            order_name="#TEST801", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/801",
            fulfilled_sku="16301", variant_title="Heart Glass / Glass / 3x3",
            product_title="Synthetic Glass", quantity=1,
            design_url="https://private.example.test/SECRET.png",
        )
        cls.printify = Workshop.objects.create(code="PRINTIFY", name="Printify")
        Workshop.objects.create(code="DREAMSHIP", name="Dreamship")
        Workshop.objects.create(code="PRINTWAY", name="Printway")
        cls.mapping = ProviderProductMapping.objects.create(
            source_sku="16301", source_variant="Heart Glass / Glass / 3x3",
            provider=cls.printify, catalog_item_id="2769", variant_id="407765",
            print_provider_id="39", print_area_key="", is_active=False,
            is_verified=False,
        )

    def check(self, upload=None, width="76.2", height="76.2", dpi=300):
        return inspect_uploaded_artwork(
            upload or image_upload(), Decimal(width), Decimal(height), dpi
        )

    def data(self):
        return {
            "provider": "PRINTIFY", "target_width_mm": "76.2",
            "target_height_mm": "76.2", "min_dpi": "300",
            "artwork": image_upload(),
        }

    def test_png_success_does_not_approve_production(self):
        report = self.check()
        self.assertEqual(report["format"], "PNG")
        self.assertEqual(report["basic_pixel_check"], "PASS_BASIC")
        self.assertAlmostEqual(report["effective_dpi_x"], 300, delta=0.1)
        self.assertFalse(report["print_ready"])
        self.assertFalse(report["file_saved"])
        self.assertFalse(report["file_sent"])

    def test_jpeg_and_insufficient_pixels(self):
        self.assertEqual(self.check(image_upload(fmt="JPEG"))["format"], "JPEG")
        self.assertEqual(
            self.check(image_upload(width=300, height=300))["basic_pixel_check"],
            "BELOW_THRESHOLD"
        )

    def test_pdf_is_metadata_only_and_never_print_ready(self):
        result = self.check(pdf_upload())
        self.assertEqual(result["format"], "PDF")
        self.assertEqual(result["page_count"], 1)
        self.assertAlmostEqual(result["page_width_mm"], 76.2, delta=0.1)
        self.assertEqual(result["basic_pixel_check"], "MANUAL_REVIEW")
        self.assertFalse(result["print_ready"])

    def test_invalid_pdf_rejected(self):
        for file in (pdf_upload(pages=2), pdf_upload(encrypted=True)):
            with self.assertRaises(ArtworkInspectionError):
                self.check(file)

    def test_spoofed_corrupt_and_oversize_file_rejected(self):
        for raw in (b"MZEXE", b"PK\x03\x04ZIP", b"\x89PNG\r\n\x1a\nbad"):
            with self.assertRaises(ArtworkInspectionError):
                self.check(SimpleUploadedFile("spoof.png", raw))
        with self.assertRaises(ArtworkInspectionError):
            self.check(SimpleUploadedFile("big.png", b"x" * (MAX_BYTES + 1)))
        with self.assertRaises(ArtworkInspectionError):
            self.check(width="0")

    def test_decision_engine_compares_three_mappings_no_auto_approval(self):
        report = build_all_provider_decisions(self.line)
        self.assertEqual(len(report), 3)
        self.assertEqual(report[0]["mapping_status"], "REVIEW")
        self.assertEqual(report[1]["mapping_status"], "MISSING")
        self.assertTrue(all(not r["send_allowed"] for r in report))
        self.assertTrue(all(not r["automatic_selection"] for r in report))

    def test_mapping_and_artwork_pass_still_require_manual_signoff(self):
        self.mapping.is_active = True
        self.mapping.is_verified = True
        self.mapping.print_area_key = "front"
        self.mapping.save()
        result = build_operator_decision(self.line, "PRINTIFY", self.check())
        self.assertEqual(result["mapping_status"], "LOCAL_COMPLETE")
        self.assertEqual(result["artwork_status"], "PASS_BASIC")
        self.assertFalse(result["send_allowed"])

    def test_fulfilled_order_never_switched_even_with_good_artwork(self):
        ShopifyFulfillmentSnapshot.objects.create(
            order=self.order, financial_status="PAID",
            fulfillment_status="FULFILLED", fulfillment_count=1,
            tracking_count=1, fulfillment_order_access="UNAVAILABLE",
        )
        result = build_operator_decision(self.line, "PRINTIFY", self.check())
        self.assertEqual(result["priority"], "DO_NOT_SWITCH")
        self.assertFalse(result["send_allowed"])

    def test_staff_upload_ui_is_private_read_only_and_no_external_calls(self):
        url = reverse("routing:artwork_file_check", args=[
            self.order.pk, self.line.pk
        ])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.get") as get, patch("requests.post") as post:
            get_response = self.client.get(url)
            post_response = self.client.post(url, self.data())
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(get_response.status_code, 200)
        self.assertEqual(post_response.status_code, 200)
        self.assertContains(post_response, "PASS_BASIC")
        self.assertContains(post_response, "LIVE SEND DISABLED")
        self.assertNotContains(post_response, "SECRET.png")
        self.assertNotContains(post_response, "gid://shopify")
        self.assertEqual(FulfillmentOrder.objects.count(), 0)
        self.assertEqual(ProviderProductMapping.objects.count(), 1)

    def test_csrf_and_wrong_order_line_block(self):
        url = reverse("routing:artwork_file_check", args=[self.order.pk, self.line.pk])
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.staff)
        self.assertEqual(secure.post(url, self.data()).status_code, 403)
        other = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/9992", order_name="#OTHER",
        )
        self.client.force_login(self.staff)
        wrong = reverse("routing:artwork_file_check", args=[other.pk, self.line.pk])
        self.assertEqual(self.client.get(wrong).status_code, 404)

    def test_review_link_and_one_batch_readiness_no_network(self):
        self.client.force_login(self.staff)
        review = self.client.get(reverse(
            "routing:artwork_review", args=[self.order.pk]
        ))
        expected = reverse("routing:artwork_file_check", args=[
            self.order.pk, self.line.pk
        ])
        self.assertContains(review, expected)
        with patch("requests.get") as get, patch("requests.post") as post:
            output = StringIO()
            call_command("core_readiness_report", stdout=output)
            get.assert_not_called()
            post.assert_not_called()
        self.assertIn("LIVE ORDER CREATE/CANCEL", output.getvalue())
