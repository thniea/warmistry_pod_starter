"""Read-only API connection center; network mocked, live writes forbidden."""
import os
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from io import StringIO

from routing.connection_center import (
    check_dreamship, connection_status, run_readonly_probe,
)
from routing.provider_api import ProviderProbeError


def response(data, code=200):
    return Mock(status_code=code, ok=200 <= code < 300,
                json=Mock(return_value=data))


class DreamshipReadProbeTests(SimpleTestCase):
    @patch.dict(os.environ, {"DREAMSHIP_API_KEY": ""})
    @patch("routing.provider_api.requests.get")
    def test_missing_key_never_calls_api(self, get):
        with self.assertRaises(ProviderProbeError):
            check_dreamship()
        get.assert_not_called()

    @patch.dict(os.environ, {"DREAMSHIP_API_KEY": "SECRET-DREAMSHIP"})
    @patch("routing.provider_api.requests.get")
    def test_read_shops_only_bearer_and_minimal_limit(self, get):
        get.return_value = response({"results": [{"id": "secret-shop"}]})
        result = check_dreamship()
        self.assertEqual(result["kind"], "READ_ENDPOINT_OK")
        self.assertFalse(result["production_ready"])
        self.assertNotIn("SECRET-DREAMSHIP", str(result))
        self.assertNotIn("secret-shop", str(result))
        args, opts = get.call_args
        self.assertEqual(args[0], "https://api.dreamship.com/v1/shops/")
        self.assertEqual(opts["headers"]["Authorization"], "Bearer SECRET-DREAMSHIP")
        self.assertEqual(opts["params"], {"limit": 1, "page": 1})
        self.assertFalse(opts["allow_redirects"])
        self.assertEqual(opts["timeout"], 20)
        self.assertEqual(get.call_count, 1)

    @patch.dict(os.environ, {"DREAMSHIP_API_KEY": "SECRET-DREAMSHIP"})
    @patch("routing.provider_api.requests.get")
    def test_unknown_shape_fails_closed(self, get):
        get.return_value = response({"auth": "possibly-valid", "secret": "SECRET-DREAMSHIP"})
        with self.assertRaises(ProviderProbeError):
            check_dreamship()

    @patch.dict(os.environ, {"DREAMSHIP_API_KEY": "SECRET-DREAMSHIP"})
    @patch("routing.provider_api.requests.get")
    def test_401_redirect_and_bad_json_block(self, get):
        for code in (401, 302):
            with self.subTest(status=code):
                get.return_value = response({"secret": "SECRET-DREAMSHIP"}, code)
                with self.assertRaises(ProviderProbeError) as caught:
                    check_dreamship()
                self.assertNotIn("SECRET-DREAMSHIP", str(caught.exception))
        get.return_value = response({"results": []})
        get.return_value.json.side_effect = ValueError("SECRET-DREAMSHIP")
        with self.assertRaises(ProviderProbeError) as caught:
            check_dreamship()
        self.assertNotIn("SECRET-DREAMSHIP", str(caught.exception))

    @patch.dict(os.environ, {"DREAMSHIP_API_KEY": "SECRET-DREAMSHIP"})
    @patch("routing.provider_api.requests.get")
    def test_check_dreamship_command_has_no_token_in_output(self, get):
        get.return_value = response([{"secret": "SECRET-DREAMSHIP"}])
        output = StringIO()
        call_command("check_dreamship_connection", stdout=output)
        self.assertIn("READ ENDPOINT OK", output.getvalue())
        self.assertNotIn("SECRET-DREAMSHIP", output.getvalue())

    @patch("routing.connection_center.fetch_order_structure")
    def test_teeinblue_requires_reference_and_returns_no_pii(self, fetch):
        with self.assertRaises(ProviderProbeError):
            run_readonly_probe("TEEINBLUE", order_ref="")
        fetch.assert_not_called()
        fetch.return_value = {"kind": "object", "fields": 8}
        res = run_readonly_probe("TEEINBLUE", order_ref="#TEST-99")
        fetch.assert_called_once_with("#TEST-99")
        self.assertEqual(res["kind"], "READ_STRUCTURE_ONLY")
        self.assertFalse(res["production_ready"])

    @patch("routing.connection_center.check_printify")
    def test_printify_metadata_summary_no_shop_title(self, check):
        check.return_value = {"shops_in_response": 2,
                              "shops": [{"title": "Private Shop"}]}
        result = run_readonly_probe("PRINTIFY")
        self.assertIn("2", result["metadata"])
        self.assertNotIn("Private Shop", str(result))

    @patch("routing.connection_center.check_printway")
    def test_printway_success_not_claim_prod_ready(self, check):
        check.return_value = {"first_page_count": 1}
        result = run_readonly_probe("PRINTWAY")
        self.assertEqual(result["kind"], "READ_SCHEMA_NEEDS_CONFIRMATION")
        self.assertFalse(result["production_ready"])

    def test_rejects_unlisted_connector(self):
        with self.assertRaises(ProviderProbeError):
            run_readonly_probe("FAKE")


class ApiConnectionCenterViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user(
            "connections-staff", password="SyntheticTest!", is_staff=True
        )
        cls.guest = get_user_model().objects.create_user(
            "connections-guest", password="SyntheticTest!"
        )

    def test_staff_only_and_get_makes_zero_network_requests(self):
        url = reverse("routing:api_connections")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        with patch("requests.get") as get, patch("requests.post") as post:
            page = self.client.get(url)
            get.assert_not_called()
            post.assert_not_called()
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "API Connection Center")
        self.assertContains(page, "Dreamship")
        self.assertContains(page, "Teeinblue")
        self.assertContains(page, "LIVE SEND DISABLED")

    def test_post_has_explicit_one_probe_no_db_mutation(self):
        url = reverse("routing:api_connections")
        self.client.force_login(self.staff)
        with patch("routing.views.run_readonly_probe") as probe:
            probe.return_value = {
                "kind": "READ_ENDPOINT_OK",
                "summary": "Read-only GET succeeded.",
                "metadata": "One page checked.",
                "production_ready": False,
            }
            page = self.client.post(url, {"provider": "DREAMSHIP"})
            self.assertEqual(page.status_code, 200)
            probe.assert_called_once_with("DREAMSHIP", order_ref="")
        self.assertContains(page, "Read-only GET succeeded.")
        self.assertContains(page, "LIVE SEND DISABLED")

    def test_csrf_required_for_probe(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        url = reverse("routing:api_connections")
        with patch("routing.views.run_readonly_probe") as probe:
            res = strict.post(url, {"provider": "PRINTIFY"})
            self.assertEqual(res.status_code, 403)
            probe.assert_not_called()

    def test_provider_error_safe_and_not_persisted(self):
        self.client.force_login(self.staff)
        url = reverse("routing:api_connections")
        with patch("routing.views.run_readonly_probe") as probe:
            probe.side_effect = ProviderProbeError("Thiếu quyền GET")
            page = self.client.post(url, {"provider": "PRINTIFY"})
            self.assertContains(page, "Thiếu quyền GET")
        refreshed = self.client.get(url)
        self.assertNotContains(refreshed, "Thiếu quyền GET")

    def test_dashboard_link(self):
        self.client.force_login(self.staff)
        dashboard = self.client.get(reverse("routing:dashboard"))
        self.assertContains(dashboard, reverse("routing:api_connections"))
