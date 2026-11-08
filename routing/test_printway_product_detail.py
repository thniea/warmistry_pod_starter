"""Mock-only tests for Printway product detail: no order creation."""
from io import StringIO
import os
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import SimpleTestCase

from routing.printway_product_detail import inspect_printway_product
from routing.provider_api import ProviderProbeError


def product_response(*, code="CSSGO", success=True):
    return Mock(
        status_code=200,
        ok=True,
        json=Mock(return_value={
            "success": success,
            "message": "ok",
            "data": {
                "code": code,
                "product_name": "Custom Shape Stained Glass Ornament",
                "variants": [
                    {
                        "variant_title": "Glass Heart 3x3",
                        "variant_id": "TEST-GLASS-V1",
                        "item_sku": "TEST-GLASS-SKU",
                        "availability": "available",
                        "attributes": [
                            {"name": "Size", "value": "3x3"},
                            {"name": "Material", "value": "Stained glass"},
                        ],
                        "locations": [{
                            "name": "US sample",
                            "made_in_location": "US",
                            "product_location": ["US-WH-TEST"],
                            "print_areas": [{
                                "key": "front",
                                "area": "Front",
                                "width": 100,
                                "height": 100,
                                "resolution": 300,
                                "file_format": "PNG",
                            }],
                        }],
                    },
                ],
            },
        }),
    )


class PrintwayProductDetailTests(SimpleTestCase):
    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-TEST-TOKEN"})
    @patch("routing.printway_product_detail.requests.post")
    def test_exact_product_and_print_areas(self, post):
        post.return_value = product_response()
        result = inspect_printway_product("CSSGO")
        self.assertEqual(result["code"], "CSSGO")
        self.assertEqual(result["variant_count"], 1)
        self.assertEqual(result["variants"][0]["variant_id"], "TEST-GLASS-V1")
        self.assertEqual(result["variants"][0]["locations"][0]["areas"][0]["key"], "front")
        self.assertFalse(result["verified_for_production"])
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], "https://apis.printway.io/v3/products/detail")
        self.assertEqual(post.call_args.kwargs["json"], {"code": "CSSGO"})
        self.assertEqual(post.call_args.kwargs["headers"]["pw-access-token"], "FAKE-TEST-TOKEN")
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        self.assertNotIn("FAKE-TEST-TOKEN", str(result))

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": ""})
    @patch("routing.printway_product_detail.requests.post")
    def test_missing_token_fails_without_request(self, post):
        with self.assertRaises(ProviderProbeError):
            inspect_printway_product("CSSGO")
        post.assert_not_called()

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-TEST-TOKEN"})
    @patch("routing.printway_product_detail.requests.post")
    def test_invalid_product_code_fails_without_request(self, post):
        with self.assertRaises(ProviderProbeError):
            inspect_printway_product("../orders/create")
        post.assert_not_called()

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-TEST-TOKEN"})
    @patch("routing.printway_product_detail.requests.post")
    def test_response_different_product_is_blocked(self, post):
        post.return_value = product_response(code="RCO")
        with self.assertRaises(ProviderProbeError):
            inspect_printway_product("CSSGO")
        post.assert_called_once()

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-TEST-TOKEN"})
    @patch("routing.printway_product_detail.requests.post")
    def test_business_failure_is_blocked(self, post):
        post.return_value = product_response(success=False)
        with self.assertRaises(ProviderProbeError):
            inspect_printway_product("CSSGO")

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-TEST-TOKEN"})
    @patch("routing.printway_product_detail.requests.post")
    def test_auth_error_never_leaks_token(self, post):
        post.return_value = Mock(status_code=403, ok=False)
        with self.assertRaises(ProviderProbeError) as e:
            inspect_printway_product("CSSGO")
        self.assertNotIn("FAKE-TEST-TOKEN", str(e.exception))

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-TEST-TOKEN"})
    @patch("routing.printway_product_detail.requests.post")
    def test_cli_does_not_print_token_and_only_reads_catalog(self, post):
        post.return_value = product_response()
        out = StringIO()
        call_command("inspect_printway_product", code="CSSGO", stdout=out)
        self.assertIn("Print area: front", out.getvalue())
        self.assertNotIn("FAKE-TEST-TOKEN", out.getvalue())
        self.assertNotIn("CREATE ORDER", out.getvalue())
        self.assertEqual(post.call_count, 1)

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-TEST-TOKEN"})
    @patch("routing.printway_product_detail.requests.post")
    def test_invalid_vendor_shape_fails_closed(self, post):
        post.return_value = Mock(
            status_code=200, ok=True,
            json=Mock(return_value={"success": True, "data": {"code": "CSSGO"}}),
        )
        with self.assertRaises(ProviderProbeError):
            inspect_printway_product("CSSGO")
