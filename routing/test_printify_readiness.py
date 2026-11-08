"""Mock-only tests for Printify US shipping and size check; no real sends."""
import os
from io import StringIO
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import SimpleTestCase

from routing.printify_readiness import inspect_printify_variant_readiness
from routing.provider_api import ProviderProbeError


def response(data):
    return Mock(status_code=200, ok=True, json=Mock(return_value=data))


def normal_responses(shipping_profiles=None, size_guide=None):
    profiles = shipping_profiles if shipping_profiles is not None else [{
        "variant_ids": [112437, 112438],
        "countries": ["US", "CA"],
        "first_item": {"cost": 399, "currency": "USD"},
        "additional_items": {"cost": 199, "currency": "USD"},
    }]
    return [
        response({"id": 1611, "title": "Crystal Glass Ornament"}),
        response([{"id": 332, "title": "Printdoors"}]),
        response({"variants": [
            {"id": 112437, "title": "Heart / One Size", "is_available": True},
            {"id": 112438, "title": "Round / One Size", "is_available": True},
        ]}),
        response(size_guide if size_guide is not None else {"sizes": [], "types": []}),
        response({"profiles": profiles, "handling_time": {"value": 2, "unit": "day"}}),
    ]


class PrintifyReadinessTests(SimpleTestCase):
    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_heart_variant_us_shipping_and_cents(self, get):
        get.side_effect = normal_responses()
        result = inspect_printify_variant_readiness(1611, 332, 112437)
        self.assertTrue(result["us_shipping_listed"])
        self.assertEqual(result["us_shipping_profiles"][0]["first_item"], "3.99 USD")
        self.assertEqual(result["variant_title"], "Heart / One Size")
        self.assertFalse(result["verified_for_production"])
        self.assertFalse(result["can_dispatch"])
        self.assertEqual(get.call_count, 5)
        self.assertIn("/shipping.json", get.call_args.args[0])
        self.assertNotIn("FAKE-ONLY", str(result))

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_us_not_listed_is_not_production_approval(self, get):
        get.side_effect = normal_responses(shipping_profiles=[{
            "variant_ids": [112437],
            "countries": ["CA"],
            "first_item": {"cost": 999, "currency": "USD"},
            "additional_items": {"cost": 499, "currency": "USD"},
        }])
        result = inspect_printify_variant_readiness(1611, 332, 112437)
        self.assertFalse(result["us_shipping_listed"])
        self.assertFalse(result["can_dispatch"])

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_profile_for_other_variant_not_counted(self, get):
        get.side_effect = normal_responses(shipping_profiles=[{
            "variant_ids": [112438],
            "countries": ["US"],
            "first_item": {"cost": 399, "currency": "USD"},
            "additional_items": {"cost": 199, "currency": "USD"},
        }])
        result = inspect_printify_variant_readiness(1611, 332, 112437)
        self.assertFalse(result["us_shipping_listed"])
        self.assertEqual(result["matching_shipping_profiles"], 0)

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_unknown_variant_fails_before_shipping_request(self, get):
        get.side_effect = normal_responses()
        with self.assertRaises(ProviderProbeError):
            inspect_printify_variant_readiness(1611, 332, 777777)
        self.assertEqual(get.call_count, 3)

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_invalid_ids_no_network(self, get):
        with self.assertRaises(ProviderProbeError):
            inspect_printify_variant_readiness("../orders/create", 332, 112437)
        get.assert_not_called()

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_empty_size_guide_does_not_infer_three_inches(self, get):
        get.side_effect = normal_responses()
        result = inspect_printify_variant_readiness(1611, 332, 112437)
        self.assertFalse(result["size_guide_has_values"])
        self.assertEqual(result["size_guide_sizes"], [])

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_size_guide_shows_true_heart_width_and_height(self, get):
        guide = {
            "sizes": ["Heart", "Round"],
            "types": [
                {"name": "Width", "units": "in", "ranges": [
                    {"from": "3.10", "to": "3.10"},
                    {"from": "3.00", "to": "3.00"},
                ]},
                {"name": "Height", "units": "in", "ranges": [
                    {"from": "2.90", "to": "2.90"},
                    {"from": "3.00", "to": "3.00"},
                ]},
            ],
        }
        get.side_effect = normal_responses(size_guide=guide)
        result = inspect_printify_variant_readiness(1611, 332, 112437)
        values = {(x["size"], x["measure"]): x["value"] for x in result["size_guide_measurements"]}
        self.assertEqual(values[("Heart", "Width")], "3.10")
        self.assertEqual(values[("Heart", "Height")], "2.90")
        self.assertEqual(values[("Round", "Width")], "3.00")
        self.assertEqual(values[("Round", "Height")], "3.00")
        self.assertFalse(result["can_dispatch"])

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_size_guide_missing_ranges_does_not_fabricate_dimensions(self, get):
        guide = {
            "sizes": ["Heart", "Round"],
            "types": [
                {"name": "Width", "units": "in", "ranges": []},
                {"name": "Height", "units": "in", "ranges": [
                    {"from": None, "to": ""},
                ]},
            ],
        }
        get.side_effect = normal_responses(size_guide=guide)
        result = inspect_printify_variant_readiness(1611, 332, 112437)
        self.assertEqual(result["size_guide_measurements"], [])
        self.assertFalse(result["can_dispatch"])

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_command_prints_dimensions_without_secret(self, get):
        guide = {
            "sizes": ["Heart", "Round"],
            "types": [
                {"name": "Width", "units": "in", "ranges": [
                    {"from": "3.10", "to": "3.10"},
                    {"from": "3.00", "to": "3.00"},
                ]},
            ],
        }
        get.side_effect = normal_responses(size_guide=guide)
        out = StringIO()
        call_command(
            "inspect_printify_readiness", blueprint_id="1611",
            provider_id="332", variant_id="112437", stdout=out,
        )
        self.assertIn("Heart | Width: 3.10 in", out.getvalue())
        self.assertNotIn("FAKE-ONLY", out.getvalue())

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_bad_shipping_schema_fails_closed(self, get):
        replies = normal_responses()
        replies[-1] = response({"profiles": "bad"})
        get.side_effect = replies
        with self.assertRaises(ProviderProbeError):
            inspect_printify_variant_readiness(1611, 332, 112437)

    @patch.dict(os.environ, {"PRINTIFY_API_TOKEN": "FAKE-ONLY"})
    @patch("routing.provider_api.requests.get")
    def test_command_safe_output(self, get):
        get.side_effect = normal_responses()
        out = StringIO()
        call_command(
            "inspect_printify_readiness",
            blueprint_id="1611", provider_id="332", variant_id="112437",
            stdout=out,
        )
        self.assertIn("3.99 USD", out.getvalue())
        self.assertIn("CHỈ GET", out.getvalue())
        self.assertNotIn("FAKE-ONLY", out.getvalue())
