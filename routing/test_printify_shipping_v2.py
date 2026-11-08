"""Mock-only Printify v2 US shipping method tests: no real API calls."""
from io import StringIO
import os
from unittest.mock import Mock, patch
from django.core.management import call_command
from django.test import SimpleTestCase

from routing.printify_shipping_v2 import inspect_printify_shipping_methods
from routing.provider_api import ProviderProbeError


def response(payload, status=200):
    return Mock(
        status_code=status, ok=(200 <= status < 300),
        json=Mock(return_value=payload),
    )


def rate(method="standard", variant=407765, country="US", first=479, extra=49):
    return {
        "type": f"variant_shipping_{method}_us",
        "id": str(variant),
        "attributes": {
            "shippingType": method,
            "country": {"code": country},
            "variantId": variant,
            "shippingPlanId": "not-a-real-plan",
            "handlingTime": {"from": 4, "to": 8},
            "shippingCost": {
                "firstItem": {"amount": first, "currency": "USD"},
                "additionalItems": {"amount": extra, "currency": "USD"},
            },
        },
    }


class PrintifyShippingV2Tests(SimpleTestCase):
    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "TEST-SECRET"})
    @patch("routing.printify_shipping_v2.requests.get")
    def test_methods_filter_variant_country_and_type(self, get):
        get.side_effect = [
            response({"data": [rate("economy", first=479)]}),
            response({"data": [
                rate("standard", variant=112438),
                rate("standard", country="CA"),
                rate("standard", first=589, extra=69),
            ]}),
            response({"data": []}),
            response({"data": []}, status=404),
        ]
        result = inspect_printify_shipping_methods(2769, 39, 407765)
        self.assertEqual(
            [x["status"] for x in result["methods"]],
            ["LISTED", "LISTED", "NO_US_VARIANT_PROFILE", "NOT_AVAILABLE"],
        )
        self.assertEqual(
            result["methods"][0]["rates"][0]["first_item"], "4.79 USD"
        )
        self.assertEqual(
            result["methods"][1]["rates"][0]["first_item"], "5.89 USD"
        )
        self.assertFalse(result["can_dispatch"])
        self.assertEqual(get.call_count, 4)
        self.assertTrue(all("/shipping/" in c.args[0] for c in get.call_args_list))
        self.assertTrue(all(c.kwargs["allow_redirects"] is False for c in get.call_args_list))
        self.assertNotIn("TEST-SECRET", str(result))

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "TEST-SECRET"})
    @patch("routing.printify_shipping_v2.requests.get")
    def test_wrong_variant_does_not_show_us_rate(self, get):
        get.side_effect = [response({"data": [rate(variant=999)]})] * 4
        result = inspect_printify_shipping_methods(2769, 39, 407765)
        self.assertTrue(all(x["status"] == "NO_US_VARIANT_PROFILE" for x in result["methods"]))

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "TEST-SECRET"})
    @patch("routing.printify_shipping_v2.requests.get")
    def test_http_403_does_not_leak_token(self, get):
        get.return_value = response({"error": "TEST-SECRET"}, status=403)
        with self.assertRaises(ProviderProbeError) as ctx:
            inspect_printify_shipping_methods(2769, 39, 407765)
        self.assertNotIn("TEST-SECRET", str(ctx.exception))

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": ""})
    @patch("routing.printify_shipping_v2.requests.get")
    def test_missing_token_no_request(self, get):
        with self.assertRaises(ProviderProbeError):
            inspect_printify_shipping_methods(2769, 39, 407765)
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "TEST-SECRET"})
    @patch("routing.printify_shipping_v2.requests.get")
    def test_invalid_id_blocks_before_network(self, get):
        with self.assertRaises(ProviderProbeError):
            inspect_printify_shipping_methods(2769, 39, "../orders/create")
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "TEST-SECRET"})
    @patch("routing.printify_shipping_v2.requests.get")
    def test_bad_response_fails_closed(self, get):
        get.return_value = response({"data": "unexpected"})
        with self.assertRaises(ProviderProbeError):
            inspect_printify_shipping_methods(2769, 39, 407765)

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "TEST-SECRET"})
    @patch("routing.printify_shipping_v2.requests.get")
    def test_non_us_or_invalid_money_is_unknown(self, get):
        get.side_effect = [
            response({"data": [rate("economy", first=-1, extra=10)]}),
            response({"data": []}), response({"data": []}), response({"data": []})
        ]
        result = inspect_printify_shipping_methods(2769, 39, 407765)
        self.assertEqual(result["methods"][0]["rates"][0]["first_item"], "N/A")

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "TEST-SECRET"})
    @patch("routing.printify_shipping_v2.requests.get")
    def test_command_safe_output(self, get):
        get.side_effect = [
            response({"data": [rate("economy", first=479)]}),
            response({"data": [rate("standard", first=589)]}),
            response({"data": []}), response({"data": []}, status=404),
        ]
        out = StringIO()
        call_command(
            "inspect_printify_shipping_methods",
            blueprint_id="2769", provider_id="39", variant_id="407765",
            stdout=out,
        )
        self.assertIn("ECONOMY: LISTED", out.getvalue())
        self.assertIn("4.79 USD", out.getvalue())
        self.assertNotIn("TEST-SECRET", out.getvalue())
