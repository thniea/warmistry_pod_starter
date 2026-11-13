"""Automatic artwork: all HTTP/DNS mocked; no external writes."""
import os
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from PIL import Image

from pod.models import Workshop, FulfillmentOrder
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging
from routing.models import ProviderProductMapping, TeeinblueProviderAssignment, ProviderDispatchAttempt
from routing.automatic_artwork import (
    AutoArtworkError, _download_design, _public_addresses, reference_status,
    inspect_stored_design, run_preflight, _printify_area,
)
from routing.provider_api import ProviderProbeError

HOST = "cdn.example.com"
URL = "https://" + HOST + "/art.png?signature=PRIVATE"
VARIANTS = {"variants": [
    {"id": 407765, "title": "Heart", "placeholders": [
        {"position": "front", "width": 900, "height": 900, "decoration_method": "dtg"},
    ]},
    {"id": 42, "title": "Other", "placeholders": []},
]}


def image_bytes(w=945, h=886):
    buf = BytesIO()
    Image.new("RGB", (w, h)).save(buf, "PNG")
    return buf.getvalue()


class SafeDownloadTests(SimpleTestCase):
    @patch.dict(os.environ, {"ARTWORK_TRUSTED_HOSTS": HOST})
    def test_exact_host_only_no_preview_fallback(self):
        for url in ("http://"+HOST+"/a", "https://"+HOST+".evil.com/a",
                    "https://user@"+HOST+"/a", "https://"+HOST+":8080/a",
                    "https://127.0.0.1/a", "https://"+HOST+"/a#x"):
            with self.subTest(url=url):
                self.assertFalse(reference_status(SimpleNamespace(
                    design_url=url, customization_image_url=""))["can_fetch"])
        self.assertEqual(reference_status(SimpleNamespace(
            design_url="", customization_image_url=URL))["status"], "PREVIEW_ONLY")
        self.assertTrue(reference_status(SimpleNamespace(
            design_url=URL, customization_image_url=""))["can_fetch"])

    @patch("routing.automatic_artwork.socket.getaddrinfo")
    def test_mixed_private_dns_answers_rejected(self, dns):
        dns.return_value = [(2, 1, 6, "", ("93.184.216.34", 443)),
                            (2, 1, 6, "", ("127.0.0.1", 443))]
        with self.assertRaises(AutoArtworkError):
            _public_addresses(HOST)

    @patch.dict(os.environ, {"ARTWORK_TRUSTED_HOSTS": HOST})
    @patch("routing.automatic_artwork._public_addresses", return_value=["93.184.216.34"])
    @patch("routing.automatic_artwork.urllib3.HTTPSConnectionPool")
    def test_download_pinned_tls_no_redirect_or_auth(self, pool, dns):
        response = pool.return_value.urlopen.return_value
        blob = image_bytes()
        response.status = 200
        response.headers = {"Content-Type": "image/png", "Content-Length": str(len(blob))}
        response.read.side_effect = [blob, b""]
        self.assertEqual(_download_design(URL), blob)
        self.assertEqual(pool.call_args.args[0], "93.184.216.34")
        self.assertEqual(pool.call_args.kwargs["server_hostname"], HOST)
        self.assertEqual(pool.call_args.kwargs["assert_hostname"], HOST)
        opts = pool.return_value.urlopen.call_args.kwargs
        self.assertFalse(opts["redirect"])
        self.assertNotIn("Authorization", opts["headers"])
        self.assertEqual(opts["headers"]["Host"], HOST)
        response.close.assert_called_once()
        pool.return_value.close.assert_called_once()

    @patch.dict(os.environ, {"ARTWORK_TRUSTED_HOSTS": HOST})
    @patch("routing.automatic_artwork._public_addresses", return_value=["93.184.216.34"])
    @patch("routing.automatic_artwork.urllib3.HTTPSConnectionPool")
    def test_redirect_and_oversize_rejected_without_read(self, pool, dns):
        response = pool.return_value.urlopen.return_value
        response.status = 302
        response.headers = {"Location": "https://evil.example/PRIVATE"}
        with self.assertRaises(AutoArtworkError) as e:
            _download_design(URL)
        self.assertNotIn("PRIVATE", str(e.exception))
        response.read.assert_not_called()
        response.status = 200
        response.headers = {"Content-Type": "image/png", "Content-Length": "9000000"}
        with self.assertRaises(AutoArtworkError):
            _download_design(URL)
        response.read.assert_not_called()

    @patch.dict(os.environ, {"ARTWORK_TRUSTED_HOSTS": HOST})
    @patch("routing.automatic_artwork._download_design")
    def test_raster_only_and_no_url_return(self, download):
        line = SimpleNamespace(design_url=URL, customization_image_url="")
        download.return_value = image_bytes()
        result = inspect_stored_design(line)
        self.assertEqual((result["width_px"], result["height_px"]), (945, 886))
        self.assertFalse(result["print_ready"])
        self.assertNotIn("PRIVATE", str(result))
        download.return_value = b"<html>not ready</html>"
        with self.assertRaises(AutoArtworkError):
            inspect_stored_design(line)


class AutoArtworkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("auto-staff", password="test-only", is_staff=True)
        cls.guest = get_user_model().objects.create_user("auto-guest", password="test-only")
        cls.order = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/90001", order_name="#SYNTH-AUTO",
            fulfillment_status="FULFILLED", financial_status="PAID",
        )
        cls.line = ShopifyLineStaging.objects.create(
            order=cls.order, shopify_line_gid="gid://shopify/LineItem/90001",
            product_title="Synthetic heart", fulfilled_sku="16301",
            variant_title="Heart Glass / Glass / 3x3", quantity=1, design_url=URL,
        )
        cls.provider = Workshop.objects.create(code="PRINTIFY", name="Printify")
        cls.mapping = ProviderProductMapping.objects.create(
            source_sku=cls.line.fulfilled_sku, source_variant=cls.line.variant_title,
            provider=cls.provider, catalog_item_id="2769", print_provider_id="39",
            variant_id="407765", print_area_key="front", is_active=False,
        )

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE", "ARTWORK_TRUSTED_HOSTS": HOST})
    @patch("routing.automatic_artwork._get_json", return_value=VARIANTS)
    @patch("routing.automatic_artwork._download_design")
    def test_pixel_comparison_exact_variant_area_never_activates_mapping(self, download, get):
        download.return_value = image_bytes()
        result = run_preflight(self.line, "PRINTIFY")
        self.assertEqual(result["comparison"], "BELOW_CATALOG_PIXEL_SIZE")
        self.assertEqual(result["catalog"]["area"]["width_px"], 900)
        self.assertEqual(get.call_args.args[0],
            "https://api.printify.com/v1/catalog/blueprints/2769/print_providers/39/variants.json")
        download.return_value = image_bytes(900, 900)
        self.assertEqual(run_preflight(self.line, "PRINTIFY")["comparison"], "MEETS_CATALOG_PIXEL_SIZE")
        self.mapping.refresh_from_db()
        self.assertFalse(self.mapping.is_active)
        self.assertFalse(self.mapping.is_verified)
        self.assertFalse(result["can_send"])
        self.assertFalse(TeeinblueProviderAssignment.objects.exists())
        self.assertFalse(ProviderDispatchAttempt.objects.exists())
        self.assertFalse(FulfillmentOrder.objects.exists())

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE"})
    @patch("routing.automatic_artwork._get_json", return_value=VARIANTS)
    def test_missing_area_lists_candidates_not_auto_mapping(self, get):
        self.mapping.print_area_key = ""
        self.mapping.save()
        out = _printify_area(self.mapping)
        self.assertEqual(out["status"], "AREA_UNCONFIRMED")
        self.assertIsNone(out["area"])
        self.assertEqual(out["areas"][0]["position"], "front")
        self.mapping.variant_id = "999"
        with self.assertRaises(ProviderProbeError):
            _printify_area(self.mapping)

    @patch.dict(os.environ, {"ARTWORK_TRUSTED_HOSTS": ""})
    def test_unconfigured_host_and_missing_mapping_independent(self):
        result = run_preflight(self.line, "DREAMSHIP")
        self.assertTrue(result["file_error"])
        self.assertTrue(result["catalog_error"])
        self.assertFalse(result["can_send"])

    @patch.dict(os.environ, {"ARTWORK_TRUSTED_HOSTS": HOST})
    def test_view_get_no_network_csrf_and_post_only(self):
        url = reverse("routing:automatic_artwork", args=[self.order.pk, self.line.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("routing.automatic_artwork._download_design", return_value=image_bytes()) as dl:
            page = self.client.get(url)
            self.assertContains(page, HOST)
            self.assertNotContains(page, "signature=PRIVATE")
            dl.assert_not_called()
            res = self.client.post(url, {"provider":"PRINTIFY", "action":"file"})
            self.assertContains(res, "945")
            self.assertNotContains(res, "signature=PRIVATE")
            dl.assert_called_once()
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(url, {"provider":"PRINTIFY","action":"both"}).status_code, 403)
        self.assertContains(self.client.get(reverse("routing:staging_review", args=[self.order.pk])), url)
        self.assertFalse(TeeinblueProviderAssignment.objects.exists())
