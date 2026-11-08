"""No-network tests for Printify and Printway credentials and read-only probes."""
import os
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import SimpleTestCase
from django.core.management.base import CommandError

from routing.provider_api import (
    ProviderProbeError, check_printify, check_printway,
)


def response(payload, status=200):
    return Mock(
        status_code=status,
        ok=200 <= status < 300,
        json=Mock(return_value=payload),
    )


class ProviderConnectionTests(SimpleTestCase):
    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": ""})
    @patch("routing.provider_api.requests.get")
    def test_printify_missing_token_makes_no_request(self, get):
        with self.assertRaises(ProviderProbeError):
            check_printify()
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": ""})
    @patch("routing.provider_api.requests.get")
    def test_printway_missing_token_makes_no_request(self, get):
        with self.assertRaises(ProviderProbeError):
            check_printway()
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "SECRET-PRINTIFY"}, clear=False)
    @patch("routing.provider_api.requests.get")
    def test_printify_bearer_and_shops_only(self, get):
        get.return_value = response([{"id": 42, "title": "Warmistry", "sales_channel": "shopify"}])
        result = check_printify()
        self.assertEqual(result["shops_in_response"], 1)
        self.assertEqual(result["shops"][0]["shop_id"], "42")
        self.assertEqual(get.call_count, 1)
        args, kwargs = get.call_args
        self.assertEqual(args[0], "https://api.printify.com/v1/shops.json")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer SECRET-PRINTIFY")
        self.assertFalse(kwargs["allow_redirects"])
        self.assertNotIn("SECRET-PRINTIFY", str(result))

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "SECRET-PRINTIFY"}, clear=False)
    @patch("routing.provider_api.requests.get")
    def test_printify_products_optional_scope(self, get):
        get.side_effect = [
            response([{"id": 42, "title": "Warmistry"}]),
            response({"current_page": 1, "data": [{"id": "a"}]}),
        ]
        result = check_printify(shop_id=42)
        self.assertEqual(result["product_count_page"], 1)
        self.assertEqual(get.call_count, 2)
        self.assertIn("/shops/42/products.json", get.call_args.args[0])
        self.assertNotIn("SECRET-PRINTIFY", str(result))

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "SECRET-PRINTIFY"}, clear=False)
    @patch("routing.provider_api.requests.get")
    def test_printify_rejects_foreign_shop(self, get):
        get.return_value = response([{"id": 42, "title": "Warmistry"}])
        with self.assertRaises(ProviderProbeError):
            check_printify(shop_id=500)
        self.assertEqual(get.call_count, 1)

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "SECRET-PRINTWAY"}, clear=False)
    @patch("routing.provider_api.requests.get")
    def test_printway_v3_access_token_in_custom_header(self, get):
        get.return_value = response({
            "success": True, "data": [{"code": "EXAMPLE-ITEM"}]
        })
        result = check_printway()
        self.assertTrue(result["http_json_valid"])
        self.assertEqual(result["first_page_count"], 1)
        self.assertEqual(get.call_count, 1)
        args, kwargs = get.call_args
        self.assertEqual(args[0], "https://apis.printway.io/v3/products/list")
        self.assertEqual(kwargs["headers"]["pw-access-token"], "SECRET-PRINTWAY")
        self.assertEqual(kwargs["params"]["limit"], 1)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertNotIn("SECRET-PRINTWAY", str(result))

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "SECRET-PRINTWAY"}, clear=False)
    @patch("routing.provider_api.requests.get")
    def test_printway_business_error_200_is_not_success(self, get):
        get.return_value = response({"success": False, "message": "Invalid credential"})
        with self.assertRaises(ProviderProbeError):
            check_printway()

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "SECRET-PRINTIFY"}, clear=False)
    @patch("routing.provider_api.requests.get")
    def test_http_auth_error_never_leaks_credentials(self, get):
        get.return_value = response({"error": "SECRET-PRINTIFY"}, status=401)
        with self.assertRaises(ProviderProbeError) as context:
            check_printify()
        self.assertNotIn("SECRET-PRINTIFY", str(context.exception))

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "SECRET-PRINTWAY"}, clear=False)
    @patch("routing.provider_api.requests.get")
    def test_redirect_is_blocked(self, get):
        get.return_value = response({}, status=302)
        with self.assertRaises(ProviderProbeError):
            check_printway()

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": ""})
    def test_command_missing_printify_token(self):
        with self.assertRaises(CommandError):
            call_command("check_printify")
