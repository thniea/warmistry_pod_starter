"""Exercise the same order button on different campaigns, variants and faces."""
import io
import re

from PIL import Image, ImageDraw
import pytest

from app import ai_image, campaign_regions as catalog, photo_expansion as photo


def spec(area, config):
    return [area,config['key'],'Print face',*config['size'],300]


def test_storefront_publications_select_exact_variant_and_face():
    publications = catalog.seeds()
    pet = publications['1039022']['areas']
    chosen = []
    for area,base,variant,size in [('1070535','371095','9217220',[840,840]),
                                   ('1070536','371096','9217221',[945,886])]:
        face = spec(area,pet[area])
        assert face[3:5] == size
        selected = catalog.select_region(pet,variant,base,face,{})
        assert selected and len(selected['slots']) == 1
        chosen.append(selected['slots'][0]['mask'])
        assert not catalog.select_region(pet,variant,'1',face,{})
        assert not catalog.select_region(pet,'1',base,face,{})
        assert not catalog.select_region(pet,variant,base,face,{'versions':{selected['art']:'old'}})
        assert not catalog.select_region(pet,variant,base,face,{'templates':{selected['art']:'template-0'}})
    assert all(chosen) and chosen[0] != chosen[1]
    ceramic = publications['1020387']['areas']
    for area in ('1086348','1086349'):
        face = spec(area,ceramic[area])
        assert catalog.select_region(ceramic,'9340039','377197',face,{})
        assert not catalog.select_region(ceramic,'9340039','377197',[area,'wrong',*face[2:]],{})
    rectangle = publications['1063390']['areas']['1081613']
    assert rectangle['size'] == [1300,1000]
    assert any(s['mask'].startswith('users/332720/library/') for slots in rectangle['templates'].values() for s in slots)


def test_verified_shape_survives_chat_frame_and_does_not_replace_other_pixels(monkeypatch):
    size = (420,300,300)
    slot = {'layer':'layer-7','rect':[-10,10,250,240],'clip':[20,10,300,250],'mask':'fake'}
    shape = Image.new('RGBA',(200,200))
    ImageDraw.Draw(shape).ellipse((0,0,199,199),fill='white')
    monkeypatch.setattr(photo,'mask_bytes',lambda path:ai_image.png(shape))
    original = Image.new('RGBA',size[:2])
    original.paste('navy',(60,40,95,75))
    original.putpixel((275,230),(211,193,187,200))
    src = ai_image.png(original)
    region = {'slots':[slot]}
    reference = photo.guide(src,region,size)
    assert ai_image.raster(reference).size == size[:2]
    with Image.open(io.BytesIO(photo.framed_reference(reference,size))) as im:
        assert im.size == (1536,1024)
    face = Image.new('RGBA',size[:2],'green')
    ImageDraw.Draw(face).rectangle((0,0,24,299),fill='red')
    frame = photo.framed_reference(ai_image.png(face),size)
    merged = ai_image.raster(photo.compose(frame,src,region,size))
    assert merged.getpixel((75,65)) == original.getpixel((75,65))
    assert merged.getpixel((130,120)) == (0,128,0,255)
    assert merged.getpixel((275,230)) == original.getpixel((275,230))
    assert merged.getpixel((19,120))[3] == merged.getpixel((310,290))[3] == 0
    with pytest.raises(ai_image.DesignError):
        photo.compose(ai_image.png(Image.new('RGB',(300,600))),src,region,size)
    with pytest.raises(ai_image.DesignError):
        photo.guide(ai_image.png(Image.new('RGB',(310,310))),region,size)


def test_staff_button_import_and_manual_window_are_bound_to_face(auth,monkeypatch):
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.ingestion import j
    from app.models import AiArtwork, Item, Job, Order
    from app.source_routing import directory, store_directory
    from .test_ai_artwork import BASE, LAYOUT
    from .test_order_detail import input_value

    client,_ = auth
    original = Image.new('RGBA',(840,840))
    original.paste('blue',(350,350,430,430))
    monkeypatch.setattr(ai_image,'fetch_reference',lambda url:ai_image.png(original))
    with SessionLocal.begin() as db:
        store_directory(db,directory([BASE]))
        order = Order(shopify_id='mock-window',name='#WINDOW')
        db.add(order)
        db.flush()
        line = Item(order_id=order.id,shopify_id='mock-line',sku='4nv_111_45',remaining=1,provider='dreamship',
                    designs_json=j([{'key':'front','url':LAYOUT}]))
        db.add(line)
        db.flush()
        oid,iid = order.id,line.id
    order_url = f'/orders/{oid}'
    url = f'{order_url}/items/{iid}'
    page = client.get(order_url).text
    def inputs(page):
        return dict(area='front',csrf=input_value(page,'csrf'),version=input_value(page,'version'))
    mask = Image.new('RGBA',(840,840))
    ImageDraw.Draw(mask).ellipse((80,80,759,759),fill='white')
    form = inputs(page)
    files = {'template':('window.png',ai_image.png(mask),'image/png')}
    client.post(url+'/photo-window',data={**form,'confirm':'yes'},files=files)
    page = client.get(order_url).text
    assert 'Khuôn vùng ảnh do nhân viên xác nhận' in page
    link = re.search(r'data-chat-layout href="([^"]+)"',page)[1].replace('&amp;','&')
    guide = client.get(link)
    assert guide.status_code == 200 and ai_image.raster(guide.content).size == (1024,1024)
    draft = ai_image.png(Image.new('RGB',(1024,1024),'green'))
    client.post(url+'/chat-import',data={**inputs(page),'token':input_value(page,'token')},
                files={'result':('generated.png',draft,'image/png')})
    with SessionLocal() as db:
        saved = db.scalar(select(AiArtwork))
        assert saved.geometry == 'photo-layer' and (saved.width,saved.height,saved.dpi) == (840,840,300)
        result = ai_image.raster(saved.content)
        assert result.getpixel((25,25))[3] == 0 and result.getpixel((400,400)) == (0,0,255,255)
        assert result.getpixel((500,500)) == (0,128,0,255)
        assert not db.get(Item,iid).artwork_overrides and not db.scalars(select(Job)).all()
