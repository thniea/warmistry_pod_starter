import io
import re
from urllib.parse import urlsplit
from PIL import Image
from sqlalchemy import func, select

from app.artwork_gallery import design_cards
from app.artwork_storage import verify_delivery
from app.db import SessionLocal
from app.models import ArtworkFile, ArtworkOverride, Item, Job, Order, TeeinblueFulfillment
from app.ingestion import j
from app.providers import validated_artworks


def image_bytes():
    out = io.BytesIO()
    Image.new('RGB', (600, 300), 'white').save(out, format='PNG')
    return out.getvalue()


def test_separate_files_and_specs():
    uri='https://cdn.example.test/both.png'
    item=Item(printarea_key='front',designs_json=j([dict(key='artwork_back',url=uri),dict(key='artwork_front',url=uri)]))
    route={'print_areas':[['1','artwork_front','Round Front','898','898','300']]}
    cards=design_cards(item,route,None)
    assert [c['area'] for c in cards]==['front','back']
    assert cards[0]['spec'][3:5]==['898','898']
    item.designs_json=j([dict(key='_tib_design_link_1',url=uri),dict(key='_tib_design_link_2',url=uri+'?v=2')])
    cards=design_cards(item,route,None)
    assert len([c for c in cards if not c['can_upload']])==2
    assert cards[0]['originals']==[]


def test_replace_preview_payload_restore_and_protection(auth, monkeypatch):
    for name in ('ARTWORK_S3_BUCKET','ARTWORK_S3_ENDPOINT_URL','ARTWORK_S3_ACCESS_KEY_ID','ARTWORK_S3_SECRET_ACCESS_KEY'):
        monkeypatch.delenv(name,raising=False)
    # A partially configured optional S3 bucket must not disable database uploads.
    monkeypatch.setenv('ARTWORK_S3_REGION','auto')
    monkeypatch.setenv('ARTWORK_S3_BUCKET','incomplete-config')
    client,_=auth
    source=j([dict(key='artwork_front',url='https://cdn.example.test/front.png'),
              dict(key='artwork_back',url='https://cdn.example.test/back.png')])
    with SessionLocal.begin() as db:
        order=Order(shopify_id='mock-order',name='#TEST')
        db.add(order);db.flush()
        item=Item(order_id=order.id,shopify_id='mock-item',sku='TEST',provider='printway',variant_id='123',
                  designs_json=source,reviewed=True,remaining=1)
        db.add(item);db.flush()
        oid,iid=order.id,item.id
    page=client.get(f'/orders/{oid}')
    assert page.status_code==200
    assert 'Front' in page.text and 'Back' in page.text and 'Choose a PNG or JPG image' in page.text
    csrf=re.search(r'name="csrf" value="([^"]+)"',page.text).group(1)
    from app.ingestion import review_form_signature
    with SessionLocal() as db:
        old_signature=review_form_signature(db.get(Item,iid))
    base=f'/orders/{oid}/items/{iid}'
    data=image_bytes()
    def upload(area, file=data):
        return client.post(base+'/artwork-upload',data={'area':area,'csrf':csrf},
                           files={'artwork':('sample.png',file,'image/png')})
    assert 'does not match' in upload('wrong').text
    assert 'Print file replaced' in upload('back').text
    assert client.get(base+'/artwork-preview/back').content==data
    replacement = client.get(base+'/artwork-preview/back?download=true')
    assert replacement.content == data and 'attachment;' in replacement.headers['content-disposition']
    assert 'artwork-preview/back?download=true' in client.get(f'/orders/{oid}?preview=true').text
    with SessionLocal() as db:
        item=db.get(Item,iid)
        assert not item.reviewed and item.designs_json==source
        urls=validated_artworks(item)
        assert urls['front']=='https://cdn.example.test/front.png'
        parts=urlsplit(urls['back'])
        path=parts.path+'?'+parts.query
    assert client.get(path).content==data
    assert client.head(path).headers['content-length']==str(len(data))
    assert client.get(parts.path).status_code==404
    assert not verify_delivery('wrong.png',parts.query.split('=',1)[1])
    assert 'The print file or page has changed' in client.post(base+'/review',data={'csrf':csrf,'confirm':'yes','viewed_signature':old_signature}).text
    assert 'Print file replaced' in upload('back').text
    assert client.get(path).status_code==404
    assert 'Original Teeinblue file restored' in client.post(base+'/artwork-restore',data={'csrf':csrf,'area':'back'}).text
    with SessionLocal.begin() as db:
        assert db.scalar(select(func.count()).select_from(ArtworkFile))==0
        assert db.scalar(select(func.count()).select_from(ArtworkOverride))==0
        assert validated_artworks(db.get(Item,iid))['back']=='https://cdn.example.test/back.png'
        db.add(TeeinblueFulfillment(order_id=oid,blocks_dispatch=True,status='sent'))
    assert 'The print file is locked' in upload('front').text
    assert 'class="artwork-picker"' not in client.get(f'/orders/{oid}').text
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Job))==0


def test_original_download_scopes_files_to_order_and_returns_exact_bytes(auth, monkeypatch):
    import httpx
    from app.artwork_download import download_key
    client, _ = auth
    uri = 'https://cdn.teeinblue.com/designs/front.png'
    unassigned = 'https://cdn.teeinblue.com/designs/other.png'
    with SessionLocal.begin() as db:
        order = Order(shopify_id='example-one', name='#FIRST')
        other = Order(shopify_id='example-two', name='#SECOND')
        db.add_all([order, other])
        db.flush()
        order.items.append(Item(shopify_id='mock-line', designs_json=j([dict(key='front',url=uri)])))
        order.teeinblue_fulfillment = TeeinblueFulfillment(lines_json=j({
            'tib:1': {'unassigned_files': [dict(key='back',url=unassigned)]}}))
        first, second = order.id, other.id
    paths = [f'/orders/{first}/artwork-download/{download_key(url)}' for url in (uri, unassigned)]
    assert client.get(f'/orders/{second}/artwork-download/{download_key(uri)}').status_code == 404
    assert not download_key('https://unlisted.example/image.png')
    assert not download_key('https://cdn.teeinblue.com:8888/image.png')
    body = image_bytes()
    def respond(request):
        assert str(request.url) in (uri, unassigned) and request.method == 'GET'
        return httpx.Response(200, content=body, headers={'content-type':'image/png'})
    http_client = httpx.AsyncClient
    monkeypatch.setattr('app.artwork_download.httpx.AsyncClient',
                        lambda **kwargs: http_client(transport=httpx.MockTransport(respond), **kwargs))
    for path in paths:
        response = client.get(path)
        assert response.content == body and response.headers['content-type'] == 'image/png'
        assert response.headers['content-disposition'].startswith('attachment; filename="FIRST-')
