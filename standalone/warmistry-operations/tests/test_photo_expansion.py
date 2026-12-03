import io
from types import SimpleNamespace

from PIL import Image
import pytest

from app import ai_image, photo_expansion as photo
from app.teeinblue_personalization import sources, original_url


def test_template_and_active_upload_are_bound_to_one_face():
    data = {'1306775':'template-654359','layer-526124-upload-id':70,'layer-526124-data':{
        'uploaded_history':[{'customerUploadId':69,'originPath':'r2:customers/uploads/old.jpg'},
                            {'customerUploadId':70,'originPath':'r2:customers/uploads/new.jpg'}]},
        'layer-896434':'Mock names','layer-505149':'2030'}
    face = sources({'customization':{'data':{'values':data}}})
    assert face['photos'] == ['https://cdnx.teeinblue.com/r2/customers/uploads/new.jpg']
    assert face['fields'] == [{'key':'Tên','value':'Mock names'}, {'key':'Năm','value':'2030'}]
    item = SimpleNamespace(sku='4nv_1020387_9217221')
    assert photo.applicable(item,{'base':'371096'},'front',(*photo.SIZE,300),face)
    assert not photo.applicable(item,{'base':'371096'},'back',(*photo.SIZE,300),face)
    data['1306775'] = 'template-1'
    assert 'photo_template' not in sources({'customization':data})
    assert not original_url('https://cdnx.teeinblue.com/r2/customers/uploads/../private.jpg')


def test_photo_only_import_keeps_original_pixels_and_rejects_unfilled_guide():
    original = Image.new('RGBA',photo.SIZE)
    original.paste('navy',(330,150,615,440))
    original.putpixel((472,800),(248,243,229,172))
    source = ai_image.png(original)
    background = ai_image.png(Image.new('RGB',photo.SIZE,'green'))
    with Image.open(io.BytesIO(photo.compose(background,source))) as result:
        assert result.size == photo.SIZE and round(result.info['dpi'][0]) == 300
        assert result.getpixel((472,800)) == original.getpixel((472,800))
        assert result.getpixel((472,220)) == original.getpixel((472,220))
        assert result.getpixel((110,270)) == (0,128,0,255)
        assert result.getpixel((0,0))[3] == 0
    for invalid in (source, photo.guide(source), ai_image.png(Image.new('RGB',(200,400)))):
        with pytest.raises(ai_image.DesignError):
            photo.compose(invalid,source)


def test_uuid_detail_requires_same_order_line_and_design():
    import httpx
    from app.teeinblue import _read_face_details, _face_sources
    uid = '00000000-1111-4111-8111-000000000001'
    url = 'https://cdn.teeinblue.com/designs/' + uid + '/synthetic.png'
    item = SimpleNamespace(id=1, shopify_id='12', properties_json='[]')
    order = SimpleNamespace(shopify_id='gid://shopify/Order/22', items=[item])
    area = {'key':'front','url':url}
    remote = {'platform_line_item_id':'12','print_areas':[area]}
    doc = {'platform_order_id':22, 'line_items':[remote]}
    detail = {'uuid': uid,'designs':[{'key':'front','url':url}],'data':{'1306775':'template-654359',
              'layer-526124-upload-id':70,'layer-896434':'Mock'},'customer_uploads':[{
              'original_url':'https://cdnx.teeinblue.com/r2/customers/uploads/fixture.jpg'}]}
    calls = []
    def get(address, **kwargs):
        assert str(address).startswith('https://api.teeinblue.com/openapi/v1/customizations/' + uid + '?')
        calls.append(1)
        return httpx.Response(200, request=httpx.Request('GET', address), json=detail)
    _read_face_details({**doc,'platform_order_id':23}, order, {}, get)
    assert not calls
    _read_face_details(doc, order, {}, get)
    face = _face_sources(remote, {})['front']
    assert calls == [1] and face['photo_template'] == photo.PROFILE and len(face['photos']) == 1
    remote['print_areas'] = [{'key':'front','url':url}]
    detail['designs'].append({'key':'back','url':url+'-back'})
    _read_face_details(doc, order, {}, get)
    assert 'customer_uploads' not in remote['print_areas'][0]
