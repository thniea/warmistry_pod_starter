"""Guided Product Mapping: no real provider order APIs or customer data."""
import json
import re
from unittest.mock import patch
import httpx
from dataclasses import replace
from app.config import settings
from app.assisted_mapping import source_product, candidate_products, printway_detail, MatchingError
from app.db import SessionLocal
from app.models import DirectSku,Mapping

SAMPLE={
    "id":"777","code":"CRORUS","name":"Ceramic ornament",
    "variants":[{"id":"123","sku":"10017849","name":"Round double sided","size":"3in","color":""}],
    "print_areas":[{"key":"front","name":"Front"},{"key":"back","name":"Back"}],
    "made_in_location":"US","product_location":"PW-1","schema_fields":["variants"]
}

def test_mapping_export_includes_unmapped_orders_and_protects_cells(auth):
    import csv
    from io import StringIO
    from app.ingestion import record_order
    from .test_ingestion import fixture_order
    from app.models import DirectSku
    from app.db import SessionLocal
    client,_=auth
    with SessionLocal.begin() as db:
        record_order(db,fixture_order())
        db.add(DirectSku(shopify_sku='=A1',provider='printway',confirmed=False))
    response=client.get('/mappings/export.csv')
    assert response.status_code==200 and 'attachment' in response.headers['content-disposition']
    rows={row['Shopify SKU']:row for row in csv.DictReader(StringIO(response.content.decode('utf-8-sig')))}
    assert rows['ORN-PET-01']['Status']=='NEEDS REVIEW'
    assert rows["'=A1"]['Provider']=='printway'

def test_printway_exact_detail_uses_catalog_read_only_post():
    def handler(req):
        assert req.method=="POST" and str(req.url).endswith("/products/detail")
        assert req.read().decode()=='{"code":"CRORUS"}'
        return httpx.Response(200,json={"data":{"product_code":"CRORUS","name":"Ceramic ornament",
          "variants":[{"variant_id":str(n),"item_sku":f"sample-{n}"} for n in range(1,21)]
              + [{"variant_id":"123","item_sku":"10017849"}],
          "made_in_location":"US","product_location":"PW-1"}})
    client=httpx.Client(transport=httpx.MockTransport(handler))
    with patch("app.assisted_mapping.settings",replace(settings,printway_token="test")):
        result=printway_detail("CRORUS",http=client)
    assert len(result["variants"])==21
    assert result["variants"][-1]["id"]=="123"
    assert result["variants"][-1]["sku"]=="10017849"

def test_source_missing_teeinblue_mcp_requires_manual_crosswalk():
    with patch("app.assisted_mapping.settings",replace(settings,teeinblue_mcp_token="",teeinblue_mcp_url="")):
        result=source_product("377197")
    assert result["status"]=="manual"
    assert result["variants"]==[]

def test_wizard_renders_candidates_and_never_auto_confirms(auth):
    client,_=auth
    with patch("app.assisted_mapping.source_product",return_value={
        "id":"377197","status":"verified","name":"Round Ceramic Ornament",
        "variants":[{"id":"9340039","sku":"10017849","title":"Double-sided"}],
        "areas":[{"name":"artwork_front"},{"name":"artwork_back"}],"message":"Source verified"
    }),patch("app.assisted_mapping.candidate_products",return_value=[SAMPLE]):
        response=client.get("/mappings/assistant",params={
            "base_id":"377197","provider":"printway","code":"CRORUS"})
    assert response.status_code==200,response.text[:600]
    assert "Trợ lý tìm Product Mapping" in response.text
    assert "CRORUS" in response.text and "10017849" in response.text
    with SessionLocal() as db:
        assert db.query(DirectSku).count()==0

def test_wizard_reports_provider_catalog_error(auth):
    from app.provider_catalog_browser import CatalogError

    client,_=auth
    with patch("app.assisted_mapping.source_product",return_value={"name":"Ceramic"}), \
         patch("app.assisted_mapping.candidate_products",side_effect=CatalogError("Catalog unavailable")):
        response=client.get("/mappings/assistant",params={"base_id":"377197","provider":"dreamship"})
    assert response.status_code==200
    assert "Catalog unavailable" in response.text

def test_wizard_saves_draft_and_blocks_unverified_variant(auth):
    client,_=auth
    page=client.get("/mappings/assistant")
    assert page.status_code==200
    csrf=re.search(r'name="csrf" value="([^"]+)"',page.text).group(1)
    data=dict(csrf=csrf,base_id="377197",provider="printway",
      sku="4nv_1020387_9340039",tib_variant_id="9340039",
      provider_product="CRORUS",provider_variant_id="123",
      fulfilled_sku="10017849",printarea_keys="front,back",
      maker_location="US",product_location="PW-1")
    with patch("app.assisted_mapping.source_product",return_value={
        "status":"verified","variants":[{"id":"9340039"}]
    }),patch("app.assisted_mapping.printway_detail",return_value=SAMPLE):
        bad=client.post("/mappings/assistant/draft",
                        data={**data,"provider_variant_id":"wrong"},follow_redirects=False)
        assert bad.status_code==303
        with SessionLocal() as db:
            assert db.get(DirectSku,data["sku"]) is None
        good=client.post("/mappings/assistant/draft",data=data,follow_redirects=False)
        assert good.status_code==303
    with SessionLocal() as db:
        row=db.get(DirectSku,data["sku"])
        assert row is not None and row.confirmed is False
        assert row.provider_variant_id=="123"
        assert db.get(Mapping,data["sku"]) is None

def test_wizard_requires_manual_checks_before_approval(auth):
    client,_=auth
    import re
    from app.models import DirectSku
    from app.db import SessionLocal
    with SessionLocal.begin() as db:
        db.add(DirectSku(shopify_sku='4nv_1020387_9340039',provider='printway',
            teeinblue_product_base_id='377197',teeinblue_variant_id='9340039',
            fulfilled_sku='10017849',fulfillment_catalog_id='CRORUS',
            provider_variant_id='123',printarea_keys_json='["front","back"]',
            maker_location='US',product_location='PW-1',confirmed=False))
    page=client.get('/mappings')
    assert page.status_code==200
    token=re.search(r'name="csrf" value="([^"]+)"',page.text).group(1)
    info={'csrf':token,'sku':'4nv_1020387_9340039',
          'source_verified':'yes','product_verified':'yes',
          'variant_verified':'yes','areas_verified':'yes'}
    rejected=client.post('/mappings/assistant/approve',
                          data={**info,'areas_verified':''},follow_redirects=False)
    assert rejected.status_code==303
    with SessionLocal() as db:
        assert db.get(DirectSku,info['sku']).confirmed is False
    with patch('app.assisted_mapping.source_product',return_value={
        'status':'verified','variants':[{'id':'9340039'}]
    }),patch('app.assisted_mapping.printway_detail',return_value=SAMPLE) as catalog:
        catalog.return_value={**SAMPLE,"print_areas":[]}
        client.post('/mappings/assistant/approve',data=info,follow_redirects=False)
        with SessionLocal.begin() as db:
            assert not db.get(DirectSku,info['sku']).confirmed
            db.add(Mapping(sku=info['sku'],provider='printway',variant_id='existing'))
        catalog.return_value=SAMPLE
        client.post('/mappings/assistant/approve',data=info,follow_redirects=False)
        with SessionLocal.begin() as db:
            assert not db.get(DirectSku,info['sku']).confirmed
            existing=db.get(Mapping,info['sku'])
            assert existing.variant_id=='existing'
            db.delete(existing)
        accepted=client.post('/mappings/assistant/approve',data=info,follow_redirects=False)
    assert accepted.status_code==303
    with SessionLocal() as db:
        assert db.get(DirectSku,info['sku']).confirmed is True
        mapping=db.get(Mapping,info['sku'])
        assert mapping.provider=='printway'
        assert mapping.variant_id=='123'

def test_website_reads_fresh_product_base_from_worker(monkeypatch):
    from app import assisted_mapping as mapping
    from app.models import State
    with SessionLocal.begin() as db:
        db.add(DirectSku(shopify_sku='test-sku',provider='dreamship',teeinblue_product_base_id='123'))
    worker=replace(mapping.settings,teeinblue_mcp_token='test',teeinblue_mcp_url='https://test.example')
    monkeypatch.setattr(mapping,'settings',worker)
    with patch.object(mapping,'source_product',return_value={'id':'123','status':'verified','variants':[],'areas':[]}):
        assert mapping.refresh_draft_bases()=={'checked':1,'verified':1}
        assert mapping.refresh_draft_bases()['checked']==0
    monkeypatch.setattr(mapping,'settings',replace(worker,teeinblue_mcp_token=''))
    assert mapping.source_product('123')['status']=='verified'
    with SessionLocal.begin() as db:
        record=db.get(State,'tib_base:123')
        state=json.loads(record.value)
        state['checked_at']='2020-01-01T00:00:00+00:00'
        record.value=json.dumps(state)
    assert mapping.source_product('123')['status']=='manual'
