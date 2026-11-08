"""No network, no secret-leak regression tests for Printify Catalog."""
import os
from io import StringIO
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import SimpleTestCase

from routing.printify_catalog import search_blueprints, inspect_blueprint
from routing.provider_api import ProviderProbeError


def response(data):
    return Mock(status_code=200, ok=True, json=Mock(return_value=data))


class PrintifyCatalogTests(SimpleTestCase):
    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-SECRET"})
    @patch("routing.provider_api.requests.get")
    def test_search_uses_only_official_get_and_filters_locally(self, get):
        get.return_value = response([
            {"id": 11, "title": "Heart Glass Ornament", "brand": "Vendor", "model": "A"},
            {"id": 12, "title": "Ceramic Mug", "brand": "Brand", "model": "B"},
        ])
        result = search_blueprints("glass")
        self.assertEqual([x["blueprint_id"] for x in result["matches"]], [11])
        self.assertFalse(result["verified_for_production"])
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args[0], "https://api.printify.com/v1/catalog/blueprints.json")
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer FAKE-SECRET")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertNotIn("FAKE-SECRET", str(result))

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-SECRET"})
    @patch("routing.provider_api.requests.get")
    def test_blueprint_and_provider_variant_lookup(self, get):
        get.side_effect = [
            response({"id": 11, "title": "Glass Ornament"}),
            response([{"id": 5, "title": "Provider A"}]),
            response({"variants": [
                {"id": 101, "title": "Glass Heart 3x3", "options": [4],
                 "is_available": True},
            ]}),
        ]
        result = inspect_blueprint(11, provider_id=5)
        self.assertEqual(result["variants"][0]["id"], "101")
        self.assertEqual(get.call_count, 3)
        self.assertEqual(
            get.call_args.args[0],
            "https://api.printify.com/v1/catalog/blueprints/11/print_providers/5/variants.json",
        )
        self.assertEqual(get.call_args.kwargs["params"]["show-out-of-stock"], 1)
        self.assertFalse(result["verified_for_production"])

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-SECRET"})
    @patch("routing.provider_api.requests.get")
    def test_provider_outside_blueprint_rejected_without_variant_request(self, get):
        get.side_effect = [
            response({"id": 11, "title": "Glass Ornament"}),
            response([{"id": 5, "title": "Provider A"}]),
        ]
        with self.assertRaises(ProviderProbeError):
            inspect_blueprint(11, provider_id=44)
        self.assertEqual(get.call_count, 2)

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": ""})
    @patch("routing.provider_api.requests.get")
    def test_missing_token_no_network(self, get):
        with self.assertRaises(ProviderProbeError):
            search_blueprints("glass")
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-SECRET"})
    @patch("routing.provider_api.requests.get")
    def test_invalid_blueprint_id_no_network(self, get):
        with self.assertRaises(ProviderProbeError):
            inspect_blueprint("../orders")
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-SECRET"})
    @patch("routing.provider_api.requests.get")
    def test_wrong_blueprint_response_blocked(self, get):
        get.return_value = response({"id": 999, "title": "Other"})
        with self.assertRaises(ProviderProbeError):
            inspect_blueprint(11)

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-SECRET"})
    @patch("routing.provider_api.requests.get")
    def test_catalog_not_list_fails_closed(self, get):
        get.return_value = response({"data": "not-list"})
        with self.assertRaises(ProviderProbeError):
            search_blueprints("glass")

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-SECRET"})
    @patch("routing.provider_api.requests.get")
    def test_terminal_only_shows_safe_catalog_fields(self, get):
        get.return_value = response([
            {"id": 11, "title": "Glass Ornament", "brand": "Vendor"},
        ])
        output = StringIO()
        call_command("inspect_printify_catalog", keyword="glass", stdout=output)
        self.assertIn("Blueprint ID: 11", output.getvalue())
        self.assertNotIn("FAKE-SECRET", output.getvalue())
