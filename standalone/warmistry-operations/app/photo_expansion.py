"""Photo layer registered against Teeinblue artwork 1306775, template 654359.

The mask contains only the alpha of layer 526124's custom crop. The editor's
67% canvas places the 887 px square at (29, 0) on the 945 x 886 front.
Mask source: https://cdn.teeinblue.com/users/332720/images/260918_YNbyeIpwxeTvF2pg_large.webp
"""
from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from .ai_image import DesignError, png, raster

MASK = Path(__file__).with_name('photo_layers') / 'co2-heart-glass-front.png'
PROFILE = '1306775/654359/526124'
GUIDE_KEY = sha256(MASK.read_bytes()).hexdigest()
SIZE = (945, 886)


def applicable(item, route, area, size, face):
    return (item.sku == '4nv_1020387_9217221' and str(route['base']) == '371096'
            and area == 'front' and size == (*SIZE, 300) and face.get('photo_template') == PROFILE)


def source_layers(data):
    layout = raster(data)
    if layout.size != SIZE:
        raise DesignError('Kích thước mẫu Teeinblue đã thay đổi. Cần xác minh lại khuôn ảnh.')
    with Image.open(MASK) as file:
        mask = file.convert('L')
    return layout, mask


def guide(data):
    layout, mask = source_layers(data)
    background = Image.new('RGBA', SIZE, (240, 40, 193))
    background.putalpha(mask)
    return png(Image.alpha_composite(background, layout))


def compose(generated, original):
    layout, mask = source_layers(original)
    image = raster(generated)
    if abs((image.width / image.height) / (SIZE[0] / SIZE[1]) - 1) > .035:
        raise DesignError('Ảnh ChatGPT khác tỷ lệ khung. Hãy xuất lại theo bố cục mẫu.')
    image = image.resize(SIZE, Image.Resampling.LANCZOS)
    coverage = image.getchannel('A')
    gap = ImageChops.subtract(mask, layout.getchannel('A'))
    interior = gap.point(lambda x: 255 if x > 235 else 0)
    if not interior.getbbox():
        raise DesignError('Mẫu đã phủ vùng ảnh. Hãy đối chiếu thiết kế gốc.')
    if ImageStat.Stat(coverage, interior).mean[0] < 254:
        raise DesignError('Phần nền mới còn hở trong khuôn ảnh. Hãy mở rộng nền phủ kín vùng màu hồng.')
    red, green, blue, _ = image.split()
    pink = ImageChops.multiply(red.point(lambda v: 255 if v > 225 else 0),
                               green.point(lambda v: 255 if v < 55 else 0))
    pink = ImageChops.multiply(pink, blue.point(lambda v: 255 if 174 < v < 211 else 0))
    if ImageStat.Stat(pink, interior).mean[0] > 2.55:
        raise DesignError('Ảnh vẫn chứa vùng đánh dấu hồng. Hãy tải kết quả đã mở rộng nền.')
    image.putalpha(ImageChops.multiply(mask, coverage))
    merged = Image.alpha_composite(image, layout)
    # Preserve exact original RGBA, including transparent RGB and antialiased lettering, outside the mask.
    merged.paste(layout, mask=mask.point(lambda x: 255 if x == 0 else 0))
    return png(merged, 300)
