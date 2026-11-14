from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase
from .dreamship_catalog import inspect_dreamship_item
from .provider_api import ProviderProbeError

class DreamshipReadOnlyCatalogTests(SimpleTestCase):
    @patch.dict("os.environ", {"DREAMSHIP_API_KEY":"fake"})
    @patch("routing.dreamship_catalog._get_json")
    def test_exact_item_and_optional_variant_area(self,get):
        mapping=SimpleNamespace(catalog_item_id="123",variant_id="456",print_area_key="front")
        get.return_value={"id":123,"variants":[{"id":456}],"print_areas":[{"key":"front","sizes":[{"width":1000}]}]}
        r=inspect_dreamship_item(mapping)
        self.assertTrue(r["variant_id_found"])
        self.assertTrue(r["mapping_area_found"])
        self.assertFalse(r["can_send"])
        self.assertIsNone(r["area"])
        self.assertEqual(get.call_args.args[0],"https://api.dreamship.com/v1/items/123/")
        get.return_value={"id":123}
        r=inspect_dreamship_item(mapping)
        self.assertFalse(r["variant_id_found"])
        self.assertFalse(r["mapping_area_found"])
        get.return_value={"id":999}
        with self.assertRaises(ProviderProbeError):
            inspect_dreamship_item(mapping)
        mapping.catalog_item_id="../orders"
        with self.assertRaises(ProviderProbeError):
            inspect_dreamship_item(mapping)
        self.assertEqual(get.call_count,3)
