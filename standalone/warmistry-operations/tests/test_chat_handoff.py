"""The staff ChatGPT workflow is independent of OpenAI API billing and supplier dispatch."""
import io
import json
from zipfile import ZipFile

from PIL import Image
from sqlalchemy import select

from app import ai_image
from app.db import SessionLocal
from app.ingestion import j, review_form_signature
from app.models import AiArtwork, Item, Job, Order
from app.providers import validated_artworks
from app.source_routing import directory, store_directory
from .test_ai_artwork import BASE, LAYOUT, PHOTO, solid
from .test_order_detail import input_value


def test_offline_chat_references_draft_and_manual_selection(auth,monkeypatch):
    client,_ = auth
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    monkeypatch.setattr(ai_image,'generate',lambda *a: (_ for _ in ()).throw(AssertionError('unexpected paid request')))
    fetched=[]
    def fetch(url):
        fetched.append(url)
        return solid()
    monkeypatch.setattr(ai_image,'fetch_reference',fetch)
    with SessionLocal.begin() as db:
        store_directory(db,directory([BASE]))
        o=Order(shopify_id='mock-chat',name='#CHAT',customer_email='private@example.test')
        db.add(o); db.flush()
        i=Item(order_id=o.id,shopify_id='line-chat',sku='4nv_100_45',remaining=1, provider='dreamship',
               designs_json=j([dict(key='front',url=LAYOUT)]),properties_json=j([
               dict(key='Pet name',value='Milo'),dict(key='Photo upload',value=PHOTO)]))
        db.add(i); db.flush()
        oid,iid=o.id,i.id
    url=f'/orders/{oid}'
    line=url+f'/items/{iid}'
    page=client.get(url).text
    panel=page.split('<div class="chat-handoff',1)[1].split('</textarea>',1)[0]
    assert 'Milo' in panel and '840 × 840' in panel and '300 DPI' in panel
    assert LAYOUT not in panel and PHOTO not in panel and 'private@example.test' not in panel
    csrf=input_value(page,'csrf')
    version=input_value(page,'version')
    ref=line+'/chat-reference/front/'
    from app.artwork_download import download_key
    assert client.get(ref+'layout',params={'version':version}).status_code==200
    assert client.get(ref+download_key(PHOTO),params={'version':version}).status_code==200
    assert client.get(ref+download_key('https://cdn.shopify.com/unrelated'),params={'version':version}).status_code==404
    assert client.get(ref+'layout',params={'version':'old'}).status_code==409
    assert fetched==[LAYOUT,PHOTO]
    data={'area':'front','token':input_value(page,'token'),'version':version,'csrf':csrf,'full_canvas':'yes'}
    file={'result':('from-chat.png',solid((400,400)),'image/png')}
    for _ in range(2):
        client.post(line+'/chat-import',data=data,files=file)
    with SessionLocal() as db:
        draft=db.scalars(select(AiArtwork)).one()
        with Image.open(io.BytesIO(draft.content)) as im:
            assert im.size==(840,840) and round(im.info['dpi'][0])==300
        i=db.get(Item,iid)
        assert validated_artworks(i)['front']==LAYOUT
        assert not i.reviewed and not db.scalars(select(Job)).all()
        choose={'area':'front','version':review_form_signature(i),'draft_id':draft.id,'csrf':csrf}
    assert 'AI design selected' in client.post(line+'/ai-select',data=choose).text
    bundle=ZipFile(io.BytesIO(client.get('/tools/chat-draft-extension.zip').content))
    manifest=json.loads(bundle.read('manifest.json'))
    assert set(bundle.namelist())=={'manifest.json','warmistry.js','worker.js','composer.js'}
    assert manifest['permissions']==['storage']
    assert not manifest.get('externally_connectable')
    client.cookies.clear()
    assert client.get(ref+'layout',params={'version':version},follow_redirects=False).status_code in (401,303)

