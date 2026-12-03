"""Display metadata from supplier catalogs. Mapping identifiers are verified separately."""
import json
import re
from urllib.parse import urlsplit

GROUPS = (
    ('Ornaments', r'ornaments?'), ('Pillows', r'pillows?|cushions?'),
    ('Blankets', r'blankets?|quilts?'), ('Drinkware', r'mugs?|tumblers?|bottles?|cups?|stein'),
    ('Mats & rugs', r'mats?|rugs?|mousepads?'), ('Apparel', r'tees?|shirts?|hoodies?|sweatshirts?|jerseys?|shorts?|leggings?|jackets?'),
    ('Wall art', r'canvases|canvas prints?|posters?|wall art|suncatchers?'),
    ('Bags', r'bags?|totes?|backpacks?'), ('Phone cases', r'phone cases?'),
)

def category_labels(value):
    labels = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            item = item.get('name') or item.get('title') or item.get('label')
        if isinstance(item, str) and item.strip() and not re.fullmatch(r'(?:[0-9]+|[a-fA-F0-9]{24})',item.strip()):
            labels.append(item.strip()[:120])
    return list(dict.fromkeys(labels))

def image_url(value):
    if isinstance(value, list):
        return next((url for item in value if (url := image_url(item))), '')
    if isinstance(value, dict):
        if value.get('type') == 'video':
            return ''
        for key in ('thumbnail', 'medium', 'src', 'url', 'image_url', 'image', 'original', 'large', 'source', 'file', 'display_image', 'image_link', 'small'):
            if key in value and (url := image_url(value[key])):
                return url
    if isinstance(value, str) and len(value) <= 20000 and value.lstrip().startswith(('[','{')):
        try:
            return image_url(json.loads(value))
        except (ValueError, RecursionError):
            return ''
    if isinstance(value, str) and len(value) <= 2048:
        try:
            parts = urlsplit(value)
            if (parts.scheme == 'https' and parts.hostname and '.' in parts.hostname
                    and not parts.username and not parts.password and not any(ord(c) < 33 or c == chr(92) for c in value)):
                return value
        except ValueError:
            pass
    return ''

def presentation(row, name):
    categories = []
    for field in ('categories','category','category_name','categoryName','product_categories','product_category','product_type','item_category','item_type'):
        categories += category_labels(row.get(field))
    if isinstance(row.get('categories_text'), str):
        categories += category_labels(row['categories_text'].split(','))
    image = next((url for key in ('display_images','media','thumbnail_url','thumbnail','thumbnailUrl','image_url','imageUrl','image','images','photo','photos',
                                 'main_image','primary_image','product_image','product_images','preview_image','mockup_url','mockup_image','mockups','featured_image','preview_url','product_thumbnail','thumbnails','catalog_images','photo_url','picture','featured_media')
                  if (url := image_url(row.get(key)))), '')
    categories = list(dict.fromkeys(categories))
    group = '' if categories else next((label for label, pattern in GROUPS if re.search(r'\b(?:'+pattern+r')\b', name, re.I)), '')
    return {'categories': categories, 'group':group, 'image':image}
