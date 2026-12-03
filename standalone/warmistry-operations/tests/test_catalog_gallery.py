import json
from dataclasses import replace
from unittest.mock import patch

import httpx

from app import catalog_gallery, provider_catalog_browser as native, provider_feeds
from app.catalog_display import presentation
from app import catalog_sources
from app.config import settings
from app.db import SessionLocal
from app.models import DirectSku, Job
from app.source_routing import directory, store_directory
from .test_printify_catalog import BASE, SKU
from .test_provider_workspace import csrf


PHOTO = 'https://catalog.example/product.jpg'


def test_public_provider_metadata_and_import_compatibility():
    assert presentation({'display_images':json.dumps([{'url':PHOTO}])},'Cup')['image'] == PHOTO
    assert presentation({'mockup_url':PHOTO},'Cup')['image'] == PHOTO
    merch = presentation({'media':[{'type':'video','source':'https://example.com/video'},
                                  {'type':'image','source':PHOTO}], 'categories_text':'Home, Pillows'},'Pillow')
    assert merch == {'categories':['Home','Pillows'], 'group':'', 'image':PHOTO}
    assert presentation({'image':'javascript:alert(1)'},'Ceramic ornament')['group']=='Ornaments'
    assert not presentation({'image':'javascript:alert(1)'},'Ceramic ornament')['image']
    old = b'product_id,product_name,variant_id,sku,print_areas\n17,Mug,1,V1,front'
    row, = provider_feeds.parse_catalog(old)
    assert 'image_url' not in row
    enriched, = provider_feeds.parse_catalog(json.dumps([dict(row,category='Cups',image_url=PHOTO)]).encode())
    assert enriched['categories']==['Cups'] and enriched['image_url']==PHOTO
    from app.provider_workspace import variant_key
    assert variant_key(row)==variant_key(enriched)


def test_real_category_endpoint_and_paging(monkeypatch):
    def reply(request):
        path = request.url.path
        if path.endswith('/categories/'):
            return httpx.Response(200,json={'paging':{'next':None},'data':[{'id':7,'name':'Home'}]})
        assert path == '/v1/categories/7/items/'
        return httpx.Response(200,json={'paging':{'next':None},'data':[{'id':9,'name':'Glass ornament','display_images':[PHOTO]}]})
    monkeypatch.setattr(native,'settings',replace(settings,dreamship_token='fixture'))
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        assert native.dreamship_categories(client)==[('7','Home')]
        page = native.browse('dreamship',http=client,category='7',limit=50)
        assert page['items'][0]['image']==PHOTO and not page['has_next']


def test_printify_groups_orders_and_revalidates_selected_variant(auth,monkeypatch):
    browser,_ = auth
    ref = {'id':'ref1','title':'API #WIT999 Private Name','blueprint_id':1632,'print_provider_id':39,
           'variants':[{'id':112959,'title':'Round / one size','is_enabled':True}],
           'images':[{'src':'https://example.com/customer-art.jpg'}],
           'print_areas':[{'variant_ids':[112959],'placeholders':[{'position':'front'},{'position':'back'}]}]}
    def read(path,params=None):
        if path.endswith('blueprints.json'):
            return [{'id':1632,'title':'Ceramic ornaments','images':[PHOTO]}]
        if path.endswith('products.json'):
            return {'last_page':2,'data':[ref,dict(ref,id='ref2')]}
        if path.endswith('ref1.json'):
            return ref
        return {'variants':[{'id':112959,'placeholders':[{'position':p,'width':900,'height':900} for p in ('front','back')]}]}
    monkeypatch.setattr(catalog_gallery,'_blueprints',{})
    monkeypatch.setattr(catalog_gallery.printify_catalog,'read',read)
    with SessionLocal.begin() as db:
        store_directory(db,directory([BASE]))
    html = browser.get('/mappings/printify/catalog').text
    assert html.count('data-product="1632-39"')==1 and html.count('data-choice="112959:back, front"')==1
    assert PHOTO in html and 'Private Name' not in html and 'customer-art' not in html
    part = browser.get('/mappings/gallery/printify',params={'part':'true','page':2,'sku':SKU})
    assert part.status_code==200 and f'value="{SKU}"' in part.text and '<html' not in part.text
    form = dict(csrf=csrf(browser),product_id='ref1',sku=SKU,verified='yes',selected_variant='42')
    assert 'differs from' in browser.post('/mappings/printify/map',data=form).text
    form.update(selected_variant='112959',selected_printer='88')
    assert 'provider changed' in browser.post('/mappings/printify/map',data=form).text
    with SessionLocal() as db:
        assert db.get(DirectSku,SKU) is None
    form.update(selected_printer='39')
    assert 'Approved Printify SKU' in browser.post('/mappings/printify/map',data=form).text
    with SessionLocal() as db:
        assert db.get(DirectSku,SKU).confirmed and not db.query(Job).count()


def test_catalog_entries_for_merchize_printway_and_dreamship(auth):
    browser,_ = auth
    merch = {'products':[{'sku':'PILLOW','title':'Pillow','media':[{'source':PHOTO}],'categories_text':'Textiles, Pillows',
                         'variants':[{'sku':'P12','title':'12 inches'}]}]}
    with patch('app.merchize.Merchize.read',return_value=merch):
        html = browser.get('/mappings/new?provider=merchize').text
        assert 'Textiles' in html and PHOTO in html and 'fulfilled=P12' in html
    for provider in ('printway','dreamship'):
        row = native._normalize(dict(id=32,code='O1',name='Ceramic ornament',image=PHOTO))
        with patch.object(catalog_gallery,'browse',return_value={'items':[row],'has_next':False}), \
             patch.object(catalog_gallery,'dreamship_categories',return_value=[('7','Home')]), \
             patch.object(catalog_gallery,'printway_collections',return_value={}):
            html = browser.get('/mappings/new?provider='+provider).text
            assert PHOTO in html and 'Map this product' in html and 'Warmistry group' in html



def test_merchize_enrichment_joins_exact_supplier_sku_and_uses_official_category(monkeypatch):
    public = {'products':[{'sku':'STPPVN','slug':'plush-pet-pillow','primary_category':'641bd785e3c9d5ffe420f023',
                           'categories':['641bd785e3c9d5ffe420f023'],'media':{'type':'image','source':PHOTO}}]}
    monkeypatch.setattr(catalog_gallery,'merchize_reference',lambda:{})
    monkeypatch.setattr(catalog_gallery,'merchize_storefront',catalog_sources.cached_catalog(catalog_sources.merchize_storefront.__wrapped__))
    with patch('app.catalog_sources.httpx.get', return_value=httpx.Response(200,json=public,
              request=httpx.Request('GET','https://merchize.com'))) as called, \
         patch('app.merchize.Merchize.read',return_value={'products':[{'sku':'STPPVN','title':'Plush pillow'},
                                                                     {'sku':'OTHER','title':'Different pillow'}]}):
        cards, _ = catalog_gallery.merchize_page(1,'')
        assert 'Pillows & Covers' in cards[0]['categories'] and cards[0]['image']==PHOTO
        assert cards[1]['image']=='' and cards[1]['categories']==[]
        catalog_gallery.merchize_page(1,'')
        assert called.call_count==1

def test_printway_storefront_matches_product_ids_in_nested_supplier_categories():
    category = {'name':'Home','subCategories':[{'name':'Ornaments','productTypes':['pw-item']}]}
    payload = json.dumps([1,json.dumps({'categories':[category]},separators=(',',':'))])
    html = '<script>self.__next_f.push('+payload+')</script>'
    assert catalog_sources.printway_memberships(html)=={'pw-item':['Ornaments']}
