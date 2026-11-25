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
            if any(re.fullmatch(r'layer-[0-9]+(?:-upload-id|-data)?',str(k)) for k in node):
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
    if all(isinstance(raw.get(k),int) and raw[k] > 0 for k in ('width','height')):
        result['render_size'] = [raw['width'],raw['height']]
    if fields or 'options' in custom or 'properties' in custom:
        result['fields'] = fields
    if isinstance(raw.get('customer_uploads'), list):
        photos = [original_url(entry.get('original_url')) for entry in raw['customer_uploads'] if isinstance(entry,dict)]
        result['photos'] = list(dict.fromkeys(url for url in photos if url))[:32]
    # Template selection and layer IDs observed in this artwork's Default template.
    layers = layer_map(data)
    values = {**data, **layers}
    selections = {str(k):v for k,v in values.items() if str(k).isdigit() and isinstance(v,str)
                  and re.fullmatch(r'template-[0-9]+',v)}
    versions = {str(k)[8:]:str(v) for k,v in values.items() if re.fullmatch(r'artwork-[0-9]+',str(k))
                and str(v).isdigit()}
    active_layers = sorted(str(k)[:-10] for k,v in layers.items()
                           if re.fullmatch(r'layer-[0-9]+-upload-id',str(k)) and str(v).isdigit() and int(v)>0)
    artwork_ids = [str(a['id']) for a in raw.get('artworks') or [] if isinstance(a,dict) and str(a.get('id')).isdigit()]
    for a in raw.get('artworks') or []:
        if not isinstance(a,dict) or not str(a.get('id','')).isdigit():
            continue
        choices = a.get('templates') or []
        if len(choices) == 1 and isinstance(choices[0],dict) and str(choices[0].get('id','')).isdigit():
            selections.setdefault(str(a['id']), 'template-'+str(choices[0]['id']))
    if selections: result['templates'] = selections
    if versions: result['versions'] = versions
    if active_layers: result['upload_layers'] = active_layers
    if artwork_ids: result['artwork_ids'] = artwork_ids
    text_values = {k:str(v)[:2000] for k,v in layers.items() if re.fullmatch(r'layer-[0-9]+',str(k))
                   and isinstance(v,(str,int)) and v and '://' not in str(v) and len(str(v)) <= 2000}
    if text_values: result['layer_values'] = text_values
    originals = []
    by_layer = {}
    for layer in active_layers:
        selected_id = str(layers[layer+'-upload-id'])
        history = mapping(layers.get(layer+'-data')).get('uploaded_history')
        if isinstance(history, list):
            chosen = {original_url(entry.get('originPath')) for entry in history if isinstance(entry,dict)
                      and str(entry.get('customerUploadId')) == selected_id}
            chosen.discard('')
            if len(chosen)==1:
                originals.extend(chosen)
                by_layer[layer] = next(iter(chosen))
    if by_layer:
        result['layer_photos'] = by_layer
    if active_layers and len(originals) == len(active_layers):
        result['photos'] = list(dict.fromkeys(originals))
    selection = selections.get('1306775')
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
