"""Offline regression tests: never contact suppliers or S3."""
import io
import unittest
from PIL import Image
from app.models import Item, ArtworkOverride
from app.ingestion import j, signature
from app.providers import artwork_manifest, ProviderError
from app.artwork_storage import validate_image_bytes
from app.provider_catalog_browser import browse
from app.config import settings
from dataclasses import replace
from unittest.mock import patch
import httpx

def item_with(links):
    return Item(order_id=1,shopify_id="test-line-1",sku="WM-TEST",printarea_key="front",designs_json=j(links))

class ArtworkReplacementTest(unittest.TestCase):
    def test_single_source_url_kept(self):
        item=item_with([{"key":"_tib_design_link_1","url":"https://cdn.example.test/original.png"}])
        self.assertEqual(artwork_manifest(item)["front"],("source","https://cdn.example.test/original.png"))

    def test_staff_override_preserves_original(self):
        item=item_with([{"key":"artwork_front","url":"https://cdn.example.test/original.png"}])
        original=item.designs_json
        before=signature(item)
        item.artwork_overrides.append(ArtworkOverride(
            item_id=1,area="front",object_key="replacements/1/1/abc/front.png",
            sha256="a"*64,size_bytes=1200,mime="image/png"))
        self.assertEqual(artwork_manifest(item)["front"],("override","replacements/1/1/abc/front.png"))
        self.assertEqual(item.designs_json,original)
        self.assertNotEqual(signature(item),before)

    def test_ambiguous_two_numbered_originals_blocked(self):
        item=item_with([
            {"key":"_tib_design_link_1","url":"https://cdn.example.test/1.png"},
            {"key":"_tib_design_link_2","url":"https://cdn.example.test/2.png"}])
        with self.assertRaises(ProviderError):
            artwork_manifest(item)

    def test_two_explicit_staff_areas(self):
        item=item_with([
            {"key":"_tib_design_link_1","url":"https://cdn.example.test/1.png"},
            {"key":"_tib_design_link_2","url":"https://cdn.example.test/2.png"}])
        for side in ("front","back"):
            item.artwork_overrides.append(ArtworkOverride(item_id=1,area=side,
                object_key=f"replacements/1/1/abc/{side}.png",
                sha256="b"*64,size_bytes=5000,mime="image/png"))
        self.assertEqual(set(artwork_manifest(item)),{"front","back"})

    def test_dreamship_catalog_read_only(self):
        def handler(request):
            self.assertEqual(request.method, "GET")
            self.assertIn("/v1/items/", str(request.url))
            return httpx.Response(200,json={"paging":{},"data":[{
                "id":123,"name":"Sample Mug","item_variants":[{"id":456,"name":"White 11oz"}],
                "print_areas":[{"key":"front","name":"Front"}]}]})
        with patch("app.provider_catalog_browser.settings",replace(settings,dreamship_token="test")):
            result=browse("dreamship",http=httpx.Client(transport=httpx.MockTransport(handler)))
        self.assertEqual(result["items"][0]["variants"][0]["id"],"456")
        self.assertEqual(result["items"][0]["print_areas"][0]["key"],"front")

    def test_printway_catalog_read_only(self):
        def handler(request):
            self.assertEqual(request.method,"GET")
            self.assertIn("/v3/products/list",str(request.url))
            return httpx.Response(200,json={"data":[{"product_code":"CSSGO",
                "variants":[{"variant_id":"p-4","item_sku":"PW-100"}]}],
                "totalPage":1})
        with patch("app.provider_catalog_browser.settings",replace(settings,printway_token="test")):
            result=browse("printway",http=httpx.Client(transport=httpx.MockTransport(handler)))
        self.assertEqual(result["items"][0]["code"],"CSSGO")
        self.assertEqual(result["items"][0]["variants"][0]["sku"],"PW-100")

    def test_supplier_catalog_jinja_list_render(self):
        from pathlib import Path
        from jinja2 import Environment, FileSystemLoader
        templates=Path(__file__).resolve().parents[1] / "app" / "templates"
        env=Environment(loader=FileSystemLoader(str(templates)))
        output=env.get_template("supplier_catalog.html").render(
            catalog={"provider":"printway","page":1,"items":[{
                "id":"22","name":"Ceramic","code":"CRORUS","variants":[],
                "print_areas":[],"schema_fields":["id","variants"]}],"total_page":1},
            error="",item_id="",user=type("Staff",(),{"role":"admin"})(),
            can=lambda permission: True,role_label="Administrator",
            csrf="test",notice="",test_mode=True,config=None,obj=lambda *a,**k:{},
            request=type("Req",(),{"url":type("Url",(),{"path":"/mappings/catalog/printway"})()})())
        self.assertIn("Ceramic",output)
        self.assertIn("CRORUS",output)

    def test_png_valid_and_bad_bytes_rejected(self):
        f=io.BytesIO()
        Image.new("RGB",(300,300),(255,255,255)).save(f,format="PNG")
        mime,ext=validate_image_bytes(f.getvalue())
        self.assertEqual((mime,ext),("image/png","png"))
        with self.assertRaises(ProviderError):
            validate_image_bytes(b"not a real file")

if __name__=="__main__":
    unittest.main()
