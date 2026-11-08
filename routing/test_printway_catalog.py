"""Isolated mock-only tests for Printway catalog matching (no real network)."""
from io import StringIO
import os
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import SimpleTestCase

from routing.printway_catalog import search_printway_catalog
from routing.provider_api import ProviderProbeError


def response(rows, *, current_page=1, total_page=1):
    return Mock(
        status_code=200,
        ok=True,
        json=Mock(return_value={
            "success": True,
            "message": "ok",
            "data": rows,
            "page": current_page,
            "limit": 20,
            "totalPage": total_page,
        }),
    )


GLASS = {
    "code": "TEST-GLASS",
    "product_name": "Heart Glass Ornament",
    "variants": [
        {
            "variant_id": "GLASS-3X3",
            "item_sku": "GLASS-SKU",
            "variant_title": "Heart Glass 3x3",
            "locations": [],
        },
    ],
}
CERAMIC = {
    "code": "TEST-CERAMIC",
    "product_name": "Heart Ceramic Ornament",
    "variants": [
        {"variant_id": "CERAMIC", "item_sku": "CERAMIC-SKU",
         "variant_title": "Heart Ceramic 3x3"},
    ],
}


class PrintwayCatalogLookupTests(SimpleTestCase):
    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-ACCESS"})
    @patch("routing.provider_api.requests.get")
    def test_glass_finds_only_glass_not_ceramic(self, get):
        get.return_value = response([GLASS, CERAMIC])
        result = search_printway_catalog("glass")
        self.assertEqual([x["code"] for x in result["matches"]], ["TEST-GLASS"])
        self.assertEqual(result["matches"][0]["matched_variants"][0]["variant_id"], "GLASS-3X3")
        self.assertFalse(result["verified_for_production"])
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args[0], "https://apis.printway.io/v3/products/list")
        self.assertEqual(get.call_args.kwargs["params"]["search"], "glass")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertNotIn("FAKE-ACCESS", str(result))

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-ACCESS"})
    @patch("routing.provider_api.requests.get")
    def test_second_page_and_server_ignoring_limit(self, get):
        get.side_effect = [
            response([CERAMIC], current_page=1, total_page=3),
            response([GLASS], current_page=2, total_page=3),
            response([GLASS], current_page=3, total_page=3),
        ]
        result = search_printway_catalog("glass", max_pages=5)
        self.assertEqual(result["pages"], 3)
        self.assertEqual([x["code"] for x in result["matches"]], ["TEST-GLASS"])
        self.assertEqual(get.call_count, 3)

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-ACCESS"})
    @patch("routing.provider_api.requests.get")
    def test_same_page_repeated_stops(self, get):
        get.side_effect = [
            response([CERAMIC], total_page=12),
            response([CERAMIC], total_page=12),
        ]
        result = search_printway_catalog("glass", max_pages=10)
        self.assertEqual(result["pages"], 2)
        self.assertEqual(result["examined"], 1)
        self.assertEqual(get.call_count, 2)

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-ACCESS"})
    @patch("routing.provider_api.requests.get")
    def test_variant_match_when_product_title_differs(self, get):
        p = {
            "code": "TEST-ORN",
            "product_name": "Custom Ornament",
            "variants": [{
                "variant_title": "Frosted Glass 3x3",
                "variant_id": "V9",
                "item_sku": "SKU-V9",
            }],
        }
        get.return_value = response([p])
        result = search_printway_catalog("glass")
        self.assertEqual(result["matches"][0]["code"], "TEST-ORN")

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": ""})
    @patch("routing.provider_api.requests.get")
    def test_missing_token_makes_no_request(self, get):
        with self.assertRaises(ProviderProbeError):
            search_printway_catalog("glass")
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-ACCESS"})
    @patch("routing.provider_api.requests.get")
    def test_invalid_limit_blocks_before_network(self, get):
        with self.assertRaises(ProviderProbeError):
            search_printway_catalog("glass", max_pages=100)
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-ACCESS"})
    @patch("routing.provider_api.requests.get")
    def test_unexpected_response_structure_fails_closed(self, get):
        get.return_value = Mock(
            status_code=200, ok=True,
            json=Mock(return_value={"success": True, "data": "not a list"}),
        )
        with self.assertRaises(ProviderProbeError):
            search_printway_catalog("glass")

    @patch.dict(os.environ, {"PRINTWAY_ACCESS_TOKEN": "FAKE-ACCESS"})
    @patch("routing.provider_api.requests.get")
    def test_command_does_not_print_token(self, get):
        get.return_value = response([GLASS])
        output = StringIO()
        call_command(
            "inspect_printway_catalog", keyword="glass",
            stdout=output,
        )
        self.assertIn("TEST-GLASS", output.getvalue())
        self.assertNotIn("FAKE-ACCESS", output.getvalue())
