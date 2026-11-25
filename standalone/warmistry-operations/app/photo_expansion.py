"""Create a face-specific guide and composite an approved photo window in print coordinates."""
import math
from hashlib import sha256
from pathlib import Path

from functools import lru_cache

from PIL import Image, ImageChops, ImageStat, ImageFilter, ImageOps

from .ai_image import DesignError, png, raster

MASK = Path(__file__).with_name('photo_layers') / 'co2-heart-glass-front.png'
PROFILE = '1306775/654359/526124'
GUIDE_KEY = sha256(MASK.read_bytes()).hexdigest()
SIZE = (945, 886)


def applicable(item, route, area, size, face):
    return (str(route['base']) == '371096'
            and area == 'front' and size == (*SIZE, 300) and face.get('photo_template') == PROFILE)


def compatible_legacy(region):
    if not region or len(region['slots']) != 1:
        return False
    slot = region['slots'][0]
    return (region['art'] == '1306775' and region['template'] == 'template-654359'
            and slot['layer'] == 'layer-526124' and slot['rect'] == [29,0,887,887]
            and slot['mask'] == 'users/332720/images/260918_YNbyeIpwxeTvF2pg_large.webp'
            and not slot['placement_only'])


@lru_cache(maxsize=12)
def mask_bytes(path):
    from .ai_image import fetch_reference
    from .campaign_regions import MASK_PATH
    if not MASK_PATH.fullmatch(path):
        raise DesignError('The photo mask source is invalid.')
    return fetch_reference('https://cdn.teeinblue.com/' + path)


def source_layers(data, region, size):
    layout = raster(data)
    if layout.size != tuple(size[:2]):
        raise DesignError('The Teeinblue file dimensions differ from the registered canvas. Check the print area.')
    if region is None:
        with Image.open(MASK) as file:
            return layout, file.convert('L')
    if 'manual_alpha' in region:
        import io
        with Image.open(io.BytesIO(region['manual_alpha'])) as file:
            return layout, file.convert('L')
    mask = Image.new('L',layout.size)
    for slot in region['slots']:
        x,y,w,h = slot['rect']
        if min(w,h) < 1 or w*h > 16_000_000:
            raise DesignError('The photo layer scale is outside the verified range.')
        if slot['mask']:
            alpha = raster(mask_bytes(slot['mask'])).getchannel('A')
            if alpha.getextrema()[0] == alpha.getextrema()[1]:
                raise DesignError('The mask has no transparent cutout to check against the design.')
            tile = alpha.resize((w,h),Image.Resampling.LANCZOS)
        else:
            tile = Image.new('L',(w,h),255)
        cx,cy,cw,ch = slot['clip']
        left,top = max(0,x,cx),max(0,y,cy)
        right,bottom = min(mask.width,x+w,cx+cw),min(mask.height,y+h,cy+ch)
        if right <= left or bottom <= top:
            raise DesignError('The photo layer falls outside the print area.')
        bounds = (left,top,right,bottom)
        patch = tile.crop((left-x,top-y,right-x,bottom-y))
        mask.paste(ImageChops.lighter(mask.crop(bounds),patch),bounds)
    if not mask.getbbox():
        raise DesignError('The photo mask contains no usable area.')
    return layout,mask


def keep_alpha(region):
    return bool(region and any(s.get('placement_only') for s in region.get('slots', [])))


def guide(data, region=None, size=(*SIZE,300)):
    layout, mask = source_layers(data, region, size)
    marked = Image.new('RGBA',layout.size,(240,40,193))
    marked.putalpha(mask)
    result = layout.copy() if keep_alpha(region) else Image.alpha_composite(marked,layout)
    # A thin outline also identifies fully occupied and rectangular windows.
    eroded = ImageOps.expand(mask, 2).filter(ImageFilter.MinFilter(5)).crop((2,2,mask.width+2,mask.height+2))
    edge = ImageChops.subtract(mask,eroded)
    result.paste((240,40,193,255),mask=edge)
    return png(result)


def reference_frame(size):
    """Place the print face in a standard image-generation canvas without distortion."""
    w,h = size[:2]
    options = ((1024,1024),(1536,1024),(1024,1536))
    fw,fh = min(options,key=lambda p:abs(math.log((p[0]/p[1])/(w/h))))
    scale = min(fw/w,fh/h)
    width,height = max(1,round(w*scale)),max(1,round(h*scale))
    left,top = (fw-width)//2,(fh-height)//2
    return (fw,fh),(left,top,left+width,top+height)


def framed_reference(marked,size):
    frame,bounds = reference_frame(size)
    canvas = Image.new('RGBA',frame)
    left,top,right,bottom = bounds
    canvas.paste(raster(marked).resize((right-left,bottom-top),Image.Resampling.LANCZOS),(left,top))
    return png(canvas)


def aligned_result(data,size):
    image = raster(data)
    w,h = size[:2]
    frame,bounds = reference_frame(size)
    ratio = image.width/image.height
    face_error = abs(math.log(ratio/(w/h)))
    frame_error = abs(math.log(ratio/(frame[0]/frame[1])))
    if min(face_error,frame_error) > .015:
        raise DesignError('The ChatGPT image has a different aspect ratio from the template. Export it again using the attached frame.')
    if frame_error + .0001 < face_error:
        sx,sy = image.width/frame[0],image.height/frame[1]
        x,y,r,b = bounds
        image = image.crop((round(x*sx),round(y*sy),round(r*sx),round(b*sy)))
    return image.resize((w,h), Image.Resampling.LANCZOS)


def compose(generated, original, region=None, size=(*SIZE,300), *, reframe=False):
    layout, mask = source_layers(original, region, size)
    image = aligned_result(generated,size)
    coverage = image.getchannel('A')
    gap = ImageChops.subtract(mask, layout.getchannel('A'))
    interior = gap.point(lambda x: 255 if x > 235 else 0)
    preserve = keep_alpha(region)
    redraw = preserve or reframe or not interior.getbbox()
    target = ImageChops.multiply(mask, layout.getchannel('A')) if preserve else mask
    checked = target.point(lambda x: 255 if x > 235 else 0) if redraw else interior
    if not checked.getbbox() or ImageStat.Stat(coverage, checked).mean[0] < 254:
        raise DesignError('The new image leaves a gap. Export it again using the print area template.')
    red,green,blue,_ = image.split()
    pink = ImageChops.multiply(red.point(lambda v: 255 if v > 225 else 0),
                               green.point(lambda v: 255 if v < 55 else 0))
    pink = ImageChops.multiply(pink,blue.point(lambda v: 255 if 174 < v < 211 else 0))
    if ImageStat.Stat(pink,checked).mean[0] > 2.55:
        raise DesignError('The image still contains the pink guide. Upload the result with the background extended.')
    if redraw:
        merged = Image.composite(image,layout,target if preserve else mask)
        merged.putalpha(layout.getchannel('A') if preserve else ImageChops.lighter(layout.getchannel('A'),mask))
    else:
        image.putalpha(ImageChops.multiply(mask,coverage))
        merged = Image.alpha_composite(image,layout)
    merged.paste(layout, mask=mask.point(lambda x: 255 if x == 0 else 0))
    return png(merged,size[2])
