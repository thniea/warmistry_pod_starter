"""All images are synthetic. Neither the OpenAI API nor a supplier is contacted."""
import base64
import io
from urllib.parse import urlsplit

import httpx
import pytest
from PIL import Image, ImageDraw
from sqlalchemy import func, select

from app import ai_image
from app.ai_artwork import selected_are_current
from app.artwork_download import download_key
from app.db import SessionLocal
from app.ingestion import j, review_form_signature
from app.models import AiArtwork, Item, Job, Order, TeeinblueFulfillment
from app.providers import validated_artworks
from app.source_routing import directory, get_routes, source_for, store_directory
from .test_order_detail import input_value

LAYOUT = 'https://cdn.teeinblue.com/designs/test-face.png'
PHOTO = 'https://cdn.shopify.com/test/customer.png'
BASE = dict(base='330', provider='Dreamship', code='TEST', name='Synthetic',
            variants=[['45','77','Test','Round']], areas=[['17','artwork_front','front','840','840','300']])


def solid(size=(300,300)):
    return ai_image.png(Image.new('RGBA', size, 'red'))


def test_edit_uses_photos_and_reference_and_applies_mask_and_dpi(monkeypatch):
    photo = solid()
    mask = Image.new('RGBA',(840,840))
    ImageDraw.Draw(mask).ellipse((10,10,829,829),fill='white')
    mask = ai_image.png(mask)
    monkeypatch.setattr(ai_image,'fetch_reference',lambda _: photo)
    def fake_post(url, **args):
        assert url == 'https://api.openai.com/v1/images/edits'
        assert len(args['files']) == 3 and args['data']['input_fidelity'] == 'high'
        assert args['files'][0][0] == 'image[]' and 'Milo' in args['data']['prompt']
        return httpx.Response(200, request=httpx.Request('POST',url),
            json={'data':[{'b64_json':base64.b64encode(solid((300,200))).decode()}]})
    monkeypatch.setattr(ai_image.httpx,'post',fake_post)
    data=ai_image.generate('mock',{'text':'Milo'},[photo],LAYOUT,mask,(840,840,300))
    with Image.open(io.BytesIO(data)) as img:
        assert img.size == (840,840) and round(img.info['dpi'][0]) == 300
        assert img.getpixel((0,0))[3] == img.getpixel((420,10))[3] == 0
        assert img.getpixel((420,420))[3] == 255
    with pytest.raises(ai_image.DesignError):
        ai_image.mask_alpha(mask,(500,500))


def test_draft_select_restore_and_dispatch_guards(auth,monkeypatch):
    client,_=auth
    monkeypatch.setenv('OPENAI_API_KEY','fake')
    with SessionLocal.begin() as db:
        store_directory(db,directory([BASE]))
        order=Order(shopify_id='mock-ai-order',name='#AI')
        db.add(order); db.flush()
        item=Item(order_id=order.id,shopify_id='mock-ai-line',sku='4nv_100_45',provider='dreamship',
                  variant='Round',remaining=1,reviewed=True,designs_json=j([dict(key='artwork_front',url=LAYOUT)]),
                  properties_json=j([dict(key='Upload photo',value=PHOTO),dict(key='Pet name',value='Milo')]))
        db.add(item); db.flush()
        oid,iid=order.id,item.id
    path=f'/orders/{oid}'
    line=path+f'/items/{iid}'
    page=client.get(path).text
    csrf=input_value(page,'csrf')
    form={'csrf':csrf,'area':'front','token':input_value(page,'token'),'source_hash':input_value(page,'source_hash'),
          'photos':download_key(PHOTO),'lettering':'Pet name: Milo','full_canvas':'yes','consent':'yes'}
    calls=[]
    def fake(key,brief,photos,layout,mask,size):
        calls.append(1)
        assert photos == [PHOTO] and layout == LAYOUT and brief['customer_fields_and_exact_text']=='Pet name: Milo'
        return solid(size[:2])
    monkeypatch.setattr(ai_image,'generate',fake)
    for change in ({'area':'back'},{'photos':'missing'},{'source_hash':'old'},{'consent':''},{'full_canvas':''},{'lettering':''}):
        client.post(line+'/ai-drafts',data={**form,**change})
    assert calls==[]
    assert client.post(line+'/ai-drafts',data={**form,'csrf':'bad'}).status_code==403
    page=client.post(line+'/ai-drafts',data=form).text
    client.post(line+'/ai-drafts',data=form)
    assert len(calls)==1 and 'Select AI artwork' in page
    with SessionLocal() as db:
        draft=db.scalar(select(AiArtwork))
        item=db.get(Item,iid)
        assert validated_artworks(item)['front']==LAYOUT and item.reviewed
        choose={'csrf':csrf,'area':'front','draft_id':draft.id,'version':review_form_signature(item)}
    assert client.get(f'/orders/{oid+1}/items/{iid}/ai-drafts/'+choose['draft_id']).status_code==404
    assert 'has changed' in client.post(line+'/ai-select',data={**choose,'version':'stale'}).text
    page=client.post(line+'/ai-select',data=choose).text
    assert 'AI design selected' in page
    with SessionLocal.begin() as db:
        item=db.get(Item,iid)
        assert not item.reviewed
        signed=urlsplit(validated_artworks(item)['front'])
        serve=signed.path+'?'+signed.query
        assert client.get(serve).content==solid((840,840))
        assert selected_are_current(db,item,source_for(get_routes(db),item.sku))
        item.properties_json=j([dict(key='Pet name',value='Changed')])
        assert not selected_are_current(db,item,source_for(get_routes(db),item.sku))
    assert 'Original Teeinblue file restored' in client.post(line+'/artwork-restore',data={'csrf':csrf,'area':'front'}).text
    assert client.get(serve).status_code==404
    assert 'has changed' in client.post(line+'/ai-select',data=choose).text
    with SessionLocal.begin() as db:
        assert validated_artworks(db.get(Item,iid))=={'front':LAYOUT}
        db.add(TeeinblueFulfillment(order_id=oid,status='sent',blocks_dispatch=True))
        assert db.scalar(select(func.count()).select_from(Job))==0
    assert 'The print file is locked' in client.post(line+'/ai-drafts',data=form).text
    assert len(calls)==1


def test_read_seller_originals_per_face_without_crossing_order_lines(auth,monkeypatch):
    from app import teeinblue
    from app.ai_artwork import inputs
    from dataclasses import replace
    client,_=auth
    store='store.myshopify.com'
    monkeypatch.setattr(teeinblue,'settings',replace(teeinblue.settings, shop_domain=store,
        teeinblue_api_key='fake',teeinblue_order_url_template='https://api.teeinblue.com/openapi/v1/orders/{order_id}'))
    with SessionLocal.begin() as db:
        order=Order(shopify_id='gid://shopify/Order/123',name='#TEST')
        db.add(order); db.flush()
        for line in ('11','12'):
            db.add(Item(order_id=order.id,shopify_id='gid://shopify/LineItem/'+line,sku='4nv_100_45',remaining=1))
        oid=order.id
    uploads=[dict(key='artwork_front',updated_at='2026-10-01',customer_uploads=[{'original_url':PHOTO}],
                  customization={'options':{'Pet name':'Milo'}}),
             dict(key='artwork_back',customer_uploads=[{'original_url':PHOTO+'-back'}])]
    doc={'platform_order_id':'123','shop_domain':store,'line_items':[
        dict(id=22,shopify_line_item_id=11,print_areas=uploads),
        dict(id=23,shopify_line_item_id=12,print_areas=[dict(key='front',customer_uploads=[{'original_url':PHOTO+'-other'}])])]}
    def seller_get(url,**kwargs):
        assert url.params['include_customization']=='1'
        return httpx.Response(200,request=httpx.Request('GET',url),json=doc)
    monkeypatch.setattr(teeinblue.httpx,'get',seller_get)
    path=f'/orders/{oid}'
    result=client.post(path+'/ai-sources',data={'csrf':input_value(client.get(path).text,'csrf')})
    assert 'Teeinblue personalization retrieved' in result.text
    with SessionLocal() as db:
        order=db.get(Order,oid)
        a,b=sorted(order.items,key=lambda item:item.shopify_id)
        assert set(inputs(a,'front')[0])=={download_key(PHOTO)}
        assert 'Milo' in inputs(a,'front')[1]
        assert set(inputs(a,'back')[0])=={download_key(PHOTO+'-back')}
        assert set(inputs(b,'front')[0])=={download_key(PHOTO+'-other')}
        assert not inputs(b,'back')[0]
    assert not teeinblue._face_sources({'print_areas':[uploads[0],uploads[0]]},{})
