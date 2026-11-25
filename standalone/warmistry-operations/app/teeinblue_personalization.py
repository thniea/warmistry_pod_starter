"""Read named options and selected upload references from the Seller API."""
import json
import re
from urllib.parse import urlsplit

from .artwork_download import download_key
from .ingestion import customization_uuid, customer_fields
from .photo_expansion import PROFILE


def mapping(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def original_url(value):
    if not isinstance(value, str):
        return ''
    prefix = 'https://cdn.teeinblue.com/r2:customers/uploads/'
    if value.startswith(prefix):
        value = 'r2:customers/uploads/' + value[len(prefix):]
    if value.startswith('r2:customers/uploads/'):
        value = 'https://cdnx.teeinblue.com/r2/customers/uploads/' + value.removeprefix('r2:customers/uploads/')
    if download_key(value) and not re.search('/(?:customizations|designs)/', urlsplit(value).path):
        return value
    return ''


def face_uuid(raw):
    ids = {customization_uuid(raw.get('customization_uuid'))}
    url = raw.get('url')
    if isinstance(url, str) and url.startswith('https://cdn.teeinblue.com/designs/'):
        ids.add(customization_uuid(url.removeprefix('https://cdn.teeinblue.com/designs/').split('/')[0]))
    return ids - {''}


def layer_map(data):
    """Accept a flat layer map or one unambiguous nested map in this face."""
    matches = []
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            pairs = {str(row.get('key', row.get('name'))):row['value'] for row in node
                     if isinstance(row, dict) and 'value' in row and ('key' in row or 'name' in row)}
            if pairs:
                stack.append(pairs)
            stack.extend(v for v in node if isinstance(v, (list, dict)))
        elif isinstance(node, dict):
            if any(str(k).startswith('layer-526124') for k in node):
                matches.append(node)
            else:
                stack.extend(v for v in node.values() if isinstance(v, (list, dict)))
    return matches[0] if len(matches) == 1 else {}


def sources(raw):
    custom = mapping(raw.get('customization'))
    data = mapping(custom.get('data', custom))
    options = custom.get('properties', custom.get('options', data.get('properties', data.get('options', []))))
    fields = customer_fields(options)
    result = {}
    if fields or 'options' in custom or 'properties' in custom:
        result['fields'] = fields
    if isinstance(raw.get('customer_uploads'), list):
        photos = [original_url(entry.get('original_url')) for entry in raw['customer_uploads'] if isinstance(entry,dict)]
        result['photos'] = list(dict.fromkeys(url for url in photos if url))[:32]
    # Template selection and layer IDs observed in this artwork's Default template.
    layers = layer_map(data)
    selection = layers.get('1306775', data.get('1306775'))
    artworks = raw.get('artworks')
    listed = False
    if isinstance(artworks, list) and len(artworks) == 1 and isinstance(artworks[0], dict):
        artwork = artworks[0]
        templates = artwork.get('templates')
        listed = (str(artwork.get('id')) == '1306775' and isinstance(templates, list)
                  and len(templates) == 1 and isinstance(templates[0], dict)
                  and str(templates[0].get('id')) == '654359')
    if not layers or not (selection == 'template-654359' or (selection is None and listed)):
        return result
    result['photo_template'] = PROFILE
    for key, label in [('layer-896434','Tên'), ('layer-505149','Năm')]:
        if isinstance(layers.get(key), (str, int)):
            fields += customer_fields({label: layers[key]})
    result['fields'] = fields
    selected = str(layers.get('layer-526124-upload-id') or '')
    history = mapping(layers.get('layer-526124-data')).get('uploaded_history')
    if selected and isinstance(history, list):
        photos = {original_url(entry.get('originPath')) for entry in history if isinstance(entry,dict)
                  and str(entry.get('customerUploadId')) == selected}
        photos.discard('')
        if len(photos) == 1:
            result['photos'] = list(photos)
        elif len(photos) > 1:
            result['photos'] = []
    return result
