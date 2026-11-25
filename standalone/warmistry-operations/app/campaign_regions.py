"""Resolve a photo window from the published Teeinblue campaign, in print-face pixels.

The public storefront campaign resource is keyed by Shopify product ID. The
returned campaign, base, variant, printarea and artwork placement must agree.
Never use a product title, mockup silhouette or an order's cropped alpha as a mask.
"""
from functools import lru_cache
import gzip
import json
import math
from pathlib import Path
import re
from time import time

import httpx

MASK_PATH = re.compile(r'users/[0-9]+/(?:images|image-layers|library)/[a-zA-Z0-9_-]+\.(?:png|webp)', re.I)
LAYER_ID = re.compile(r'layer-[0-9]+')
SEED = Path(__file__).with_name('published_photo_regions.json.gz')


def objects(values):
    return [v for v in values if isinstance(v, dict)] if isinstance(values, list) else []


def one(rows, key, value):
    matches = [v for v in rows if str(v.get(key)) == str(value)]
    return matches[0] if len(matches) == 1 else {}


def box(row):
    try:
        x, y, w, h = (float(row[k]) for k in ('left','top','width','height'))
        if (not all(math.isfinite(v) and abs(v) <= 100000 for v in (x,y,w,h)) or min(w,h) <= 0
                or float(row.get('rotate') or 0) % 360 or row.get('flip_x') or row.get('flip_y')):
            return None
        return [x,y,w,h]
    except (KeyError, ValueError, TypeError):
        return None


def photo_slots(template, artwork, placement):
    # Nested group masks/conditions cannot be reconstructed from the child bounds alone.
    layers = objects(template.get('layers'))
    if any(l.get('visible', True) and (l.get('layers') or l.get('type') == 'group') for l in layers):
        return []
    slots = []
    for l in layers:
        if l.get('type') != 'photo' or l.get('visible') is False:
            continue
        ident = str(l.get('id', ''))
        rect = box(l)
        if (not LAYER_ID.fullmatch(ident) or not rect or l.get('conditions') or l.get('conditional')
                or l.get('visibility_condition')):
            return []
        mask = l.get('masked_url','') if l.get('masked_enable') else ''
        if l.get('masked_enable') and not (isinstance(mask,str) and MASK_PATH.fullmatch(mask)):
            return []
        if not mask and (l.get('photo_editor') not in ('image_placement','static') or l.get('enable_circle_cropper')):
            return []
        px,py,pw,ph = placement
        sx,sy = pw/artwork['width'], ph/artwork['height']
        if abs(sx/sy - 1) > .015:
            return []  # Non-proportional campaign placement needs registration.
        x,y,w,h = rect
        slots.append(dict(layer=ident, mask=mask, placement_only=bool(l.get('remove_bg') or l.get('effects') or (not mask and l.get('photo_editor')=='static')),
                          clip=[round(px),round(py),round(pw),round(ph)], rect=[round(px+x*sx),round(py+y*sy),
                          round(w*sx),round(h*sy)]))
    return slots


def compile_campaign(document, cid):
    if str(document.get('id')) != str(cid):
        raise ValueError('Campaign ID mismatch')
    result = {}
    for cp in objects(document.get('campaign_products')):
        product = cp.get('product') or {}
        base = str(cp.get('product_id'))
        if str(product.get('id')) != base or str(cp.get('campaign_id')) != str(cid):
            continue
        for area in objects(product.get('printareas')):
            if str(area.get('product_id')) != base:
                continue
            place = one(objects(document.get('campaign_artworks')), 'printarea_id', area.get('id'))
            art = one(objects(document.get('artworks')), 'id', place.get('artwork_id'))
            if str(place.get('campaign_id')) != str(cid) or not box(place) or not art:
                continue
            if not all(isinstance(art.get(k), (int,float)) and art[k] > 0 for k in ('width','height')):
                continue
            templates = {}
            text_labels = {}
            photo_ids = {}
            for t in objects(art.get('data')):
                tid = str(t.get('id',''))
                if not re.fullmatch('template-[0-9]+',tid):
                    continue
                templates[tid] = photo_slots(t, art, box(place))
                photo_ids[tid] = [l['id'] for l in objects(t.get('layers')) if l.get('type')=='photo'
                                  and l.get('visible',True) and LAYER_ID.fullmatch(str(l.get('id','')))]
                text_labels[tid] = {l['id']:str(l.get('form_label') or l.get('name') or '')[:160]
                    for l in objects(t.get('layers')) if l.get('type')=='text' and l.get('visible',True)
                    and not l.get('conditions') and LAYER_ID.fullmatch(str(l.get('id','')))
                    and (l.get('form_label') or l.get('name'))}
            if not templates:
                continue
            variants = []
            for v in objects(cp.get('campaign_variants')):
                detail = v.get('variant') or {}
                restricted = detail.get('printarea_ids') or ([detail['printarea_id']] if detail.get('printarea_id') else [])
                if (str(detail.get('id')) == str(v.get('variant_id')) and str(detail.get('product_id')) == base
                        and (not restricted or str(area['id']) in map(str,restricted))):
                    variants.append(str(v['variant_id']))
            result[str(area['id'])] = dict(base=base, variants=sorted(set(variants)),
                key=area.get('name'), size=[area.get('width'),area.get('height')],
                art=str(art['id']), version=str(art.get('current_version_id') or ''), templates=templates, labels=text_labels, photo_ids=photo_ids)
    return result


@lru_cache(maxsize=1)
def seeds():
    with gzip.open(SEED, 'rt') as file:
        return json.load(file)


@lru_cache(maxsize=64)
def fetch_published(cid, pid, version, interval):
    # Public catalog only. No order identifiers, customer inputs or access tokens.
    if not all(re.fullmatch('[0-9]{1,20}', v) for v in (cid,pid,version)):
        raise ValueError('Invalid catalog identifier')
    with httpx.stream('GET', f'https://api.teeinblue.com/api/merchant/campaigns/{pid}.json',
                      params={'shop':'4nvmvx-0s.myshopify.com', 'v':version},
                      timeout=httpx.Timeout(6, connect=3), follow_redirects=False) as remote:
        remote.raise_for_status()
        body = bytearray()
        for chunk in remote.iter_bytes(chunk_size=65536):
            body.extend(chunk)
            if len(body) > 6_000_000:
                raise ValueError('Campaign exceeds catalog size limit')
    return compile_campaign(json.loads(body),cid)


def catalog(db, item, cid, spec, face):
    from .dashboard_sales import CATALOG, product_id
    from .models import State, OrderListSource
    seed = seeds().get(cid)
    if not db:
        return seed['areas'] if seed else {}
    if 'photo_campaign_sources' not in db.info:
        row = db.get(State, CATALOG)
        db.info['photo_campaign_sources'] = json.loads(row.value).get('campaigns', {}) if row else {}
    published_pid = db.info['photo_campaign_sources'].get(cid)
    line = db.get(OrderListSource, item.order_id)
    line_pid = product_id(json.loads(line.product_ids or '{}').get(item.shopify_id)) if line else ''
    if published_pid and line_pid and published_pid != line_pid:
        return {}
    pid = line_pid or published_pid or (seed['pid'] if seed else '')
    if not pid:
        return {}
    if seed and pid == seed['pid']:
        original = seed['areas'].get(str(spec[0]),{})
        art = original.get('art')
        if art and original.get('version') and face.get('versions',{}).get(art) == original['version']:
            return seed['areas']
    # Re-read the public publication even if an old order has no artwork version.
    # A time-based cache key serves the same purpose as the storefront's v parameter.
    period = int(time() // 21600)
    try:
        return fetch_published(cid,pid,str(period*21600),period)
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        return {}


def select_region(areas, variant, base, spec, face):
    source = areas.get(str(spec[0]), {})
    if (source.get('base') != str(base) or variant not in source.get('variants', [])
            or source['key'] != spec[1] or list(map(str, source['size'])) != list(map(str,spec[3:5]))):
        return None
    art = source['art']
    identities = face.get('artwork_ids', [])
    if (identities and art not in identities) or (face.get('templates') and art not in face['templates']):
        return None
    version = face.get('versions', {}).get(art)
    if version and source['version'] != version:
        return None
    templates = source['templates']
    tid = face.get('templates', {}).get(art)
    if not tid and len(templates) == 1:
        tid = next(iter(templates))
    slots = templates.get(tid, [])
    if not slots:
        return None
    selected = face.get('upload_layers', [])
    if len(slots) > 1:
        slots = [s for s in slots if s['layer'] in selected]
    if len(slots) != 1 or (selected and not any(s['layer'] in selected for s in slots)):
        return None
    return {'slots': slots, 'art':art,'template':tid,'version':source['version']}
