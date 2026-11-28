"""Per-line, per-face AI drafts. Only a separate staff choice changes dispatch artwork."""
import hashlib
import os
import re
import uuid
from datetime import timedelta, timezone

from sqlalchemy import select

from . import ai_image, photo_expansion, campaign_regions
from .artwork_download import download_key
from .artwork_gallery import design_cards, edit_lock
from .artwork_storage import DB_PREFIX, delete_artwork
from .db import SessionLocal
from .ingestion import customer_fields, j, obj, observed_fields, review_form_signature
from .providers import artwork_area
from .models import Activity, AiArtwork, ArtworkFile, ArtworkOverride, DirectSku, Item, Order, utcnow
from .source_routing import get_routes, source_for
from .staff_metrics import record_rework

DesignError = ai_image.DesignError
JOB_TTL = timedelta(minutes=15)


def api_key():
    return os.getenv('OPENAI_API_KEY', '').strip()


def inputs(item, area):
    photos, text = {}, []
    rendered = {file.get('url') for file in obj(item.designs_json, []) if isinstance(file, dict)}
    rendered.add(item.preview_url)
    fields = customer_fields(obj(item.properties_json, []))
    evidence = item.order.teeinblue_fulfillment
    lines = obj(evidence.lines_json, {}).values() if evidence else ()
    faces = [line['face_sources'][area] for line in lines if line.get('item_id') == item.id
             and area in line.get('face_sources', {})]
    if len(faces) > 1:
        raise DesignError('Several personalization records match this print area. Check them in Teeinblue.')
    face = faces[0] if faces else {}
    explicit_photos = face.get('photos')
    for n, url in enumerate(explicit_photos or [], 1):
        if key := download_key(url):
            photos[key] = (f'Ảnh gốc Teeinblue · {n}', url)
    for field in fields + observed_fields(item) + face.get('fields', []):
        name, value = field['key'], field['value']
        if re.search(r'preview|mockup|design link|e-?mail|shipping|address|phone|tracking', name, re.I):
            continue
        if re.search(r'upload|photo|image|picture|hình|ảnh', name, re.I):
            if explicit_photos is None and (key := download_key(value)) and value not in rendered and not re.search(r'/(?:designs|customizations)/', value, re.I):
                photos[key] = (name, value)
                continue
        if '://' in value or value.startswith(('{', '[')):
            continue
        pair = f'{name}: {value}'
        if pair not in text:
            text.append(pair)
    return photos, '\n'.join(text), face


def context(item, route, card, db=None):
    if (not route or not card or not card['area'] or route.get('changed') or
            route.get('provider') not in ('dreamship', 'printway', 'merchize') or
            (item.provider and item.provider != route['provider'])):
        raise DesignError('Verify the variant, print area and provider against the Product Base.')
    specs = [s for s in route.get('print_areas', []) if len(s) >= 6 and artwork_area(s[1]) == card['area']]
    if len(specs) != 1 or specs[0] != card['spec']:
        raise DesignError('Could not identify a single print specification for this variant and print area.')
    if len(card['originals']) != 1 or not download_key(card['originals'][0]['url']):
        raise DesignError('This print area needs one matching original file available for download from Teeinblue.')
    size = ai_image.dimensions(card['spec'])
    photos, lettering, face = inputs(item, card['area'])
    layout = card['originals'][0]['url']
    snapshot = hashlib.sha256(j([item.id, item.sku, item.variant, item.title, route['spec'],
                                card['area'], layout, photos, lettering, face]).encode()).hexdigest()
    from .teeinblue_crosswalk import parse_shopify_campaign_sku
    parsed = parse_shopify_campaign_sku(item.sku) or {}
    cid = parsed.get('campaign_id','')
    areas = campaign_regions.catalog(db,item,cid,card['spec'],face) if cid else {}
    region = campaign_regions.select_region(areas,parsed.get('tib_variant_id'),route['base'],card['spec'],face)
    guide_key = hashlib.sha256(j(region).encode()).hexdigest() if region else ''
    area_meta = areas.get(str(card['spec'][0]),{})
    if photo_expansion.compatible_legacy(region) or (not area_meta and photo_expansion.applicable(item,route,card['area'],size,face)):
        guide_key = photo_expansion.GUIDE_KEY
    # Only share a staff-supplied window across matching, versioned artwork and template.
    art = area_meta.get('art','')
    version = face.get('versions',{}).get(art,area_meta.get('version',''))
    templates = area_meta.get('templates',{})
    template = face.get('templates',{}).get(art) or (next(iter(templates)) if len(templates)==1 else '')
    scope = [cid,item.sku,route['spec'],card['area'],size,art,version,template]
    if (face.get('artwork_ids') and art not in face['artwork_ids']) or version != area_meta.get('version') or template not in templates:
        template = ''
    photo_ids = area_meta.get('photo_ids',{}).get(template,[])
    shared = bool(art and version and template and area_meta.get('base') == str(route['base'])
                  and parsed.get('tib_variant_id') in area_meta.get('variants',[]) and len(photo_ids) == 1 and (not face.get('upload_layers') or photo_ids[0] in face['upload_layers']))
    if not shared:
        scope += [item.id,snapshot]
    if template and area_meta.get('base') == str(route['base']) and parsed.get('tib_variant_id') in area_meta.get('variants',[]):
        labels = area_meta.get('labels',{}).get(template,{})
        lines = lettering.splitlines()
        for key,label in labels.items():
            value = face.get('layer_values',{}).get(key)
            if value and f'{label}: {value}' not in lines:
                lines.append(f'{label}: {value}')
        if lines != lettering.splitlines():
            lettering = '\n'.join(lines)
            snapshot = hashlib.sha256(j([snapshot,lettering]).encode()).hexdigest()
    # Keep the canonical source fields above for existing draft hashes. Translate
    # only the labels generated by this application when presenting the design.
    for n, url in enumerate(face.get('photos') or [], 1):
        if (key := download_key(url)) and key in photos:
            photos[key] = (f'Teeinblue original photo · {n}', url)
    if face.get('photo_template') == photo_expansion.PROFILE:
        labels = {}
        for layer, old, english in (('layer-896434', 'Tên', 'Name'), ('layer-505149', 'Năm', 'Year')):
            value = face.get('layer_values', {}).get(layer)
            if value:
                labels[f'{old}: {value}'] = f'{english}: {value}'
        lettering = '\n'.join(labels.get(line, line) for line in lettering.split('\n'))
    if region and face.get('layer_photos'):
        matched = {}
        for slot in region['slots']:
            url = face['layer_photos'].get(slot['layer'])
            if key := download_key(url):
                matched[key] = (f"Teeinblue original photo · {slot['layer']}",url)
        if matched:
            photos = matched
    mask_id = 'photo-window/'+hashlib.sha256(j(scope).encode()).hexdigest()
    if db and not guide_key and (saved := db.get(ArtworkFile,mask_id)):
        region = {'manual_alpha':saved.content}
        guide_key = hashlib.sha256(saved.content).hexdigest()
    recorded_size = face.get('render_size')
    size_conflict = bool(recorded_size and list(size[:2]) != recorded_size)
    if size_conflict:
        region,guide_key = None,''
    if guide_key:
        snapshot = hashlib.sha256((snapshot + guide_key).encode()).hexdigest()
    return dict(snapshot=snapshot, guide_key=guide_key, region=region, mask_id=mask_id,
                mask_shared=shared, recorded_size=recorded_size,
                needs_window=not guide_key and (bool(photos) or any(area_meta.get('photo_ids',{}).values())),
                needs_sources=(not photos and (not area_meta or any(area_meta.get('photo_ids',{}).values())))
                    or (len(templates)>1 and not template),
                preserve_alpha=photo_expansion.keep_alpha(region),size_conflict=size_conflict,
                size=size,layout=layout,photos=photos,lettering=lettering,
                brief={'product':item.title, 'variant':item.variant, 'product_base':route['base'],
                       'face':card['raw_key'], 'area_name':card['spec'][2]})


def active(job):
    return job.status == 'pending' and job.created_at.replace(tzinfo=timezone.utc) > utcnow() - JOB_TTL


def gallery(db, order, routes, galleries):
    jobs = db.scalars(select(AiArtwork).join(Item).where(Item.order_id == order.id)
                      .order_by(AiArtwork.created_at.desc(), AiArtwork.id.desc())).all()
    views = {}
    for item in order.items:
        for card in galleries[item.id]:
            area = card['area']
            if not area:
                continue
            matches = [row for row in jobs if row.item_id == item.id and row.area == area]
            latest = next(iter(matches), None)
            ready = next((r for r in matches if r.status == 'ready'), None)
            info, reason = None, ''
            try:
                info = context(item, routes.get(item.sku), card, db)
            except DesignError as exc:
                reason = str(exc)
            views[item.id, area] = dict(info=info, reason=reason, latest=latest, ready=ready,
                pending=bool(latest and active(latest)), token=uuid.uuid4().hex,
                current=bool(ready and info and ready.source_hash == info['snapshot']),
                selected=bool(ready and card['replacement'] and card['replacement'].object_key == ready.file_key))
    return views


def bound_face(db, order_id, item_id, area):
    order = db.get(Order, order_id, with_for_update=True)
    item = db.get(Item, item_id)
    if not order or not item or item.order_id != order_id:
        from fastapi import HTTPException
        raise HTTPException(404)
    if locked := edit_lock(item, order):
        raise DesignError(locked)
    route = source_for(get_routes(db), item.sku)
    cards = design_cards(item, route, db.get(DirectSku, item.sku))
    card = next((c for c in cards if c['area'] == area and c['can_upload']), None)
    return item, context(item, route, card, db)


def start(db, tasks, order_id, item_id, area, token, source_hash, actor, picked, uploaded, lettering,
          no_text, mask, full_canvas, consent):
    item, ctx = bound_face(db, order_id, item_id, area)
    if not api_key():
        raise DesignError('An administrator must configure OPENAI_API_KEY on Render.')
    if not re.fullmatch(r'[a-f0-9]{32}', token) or ctx['snapshot'] != source_hash:
        raise DesignError('The order data has changed. Reload the order.')
    if db.scalar(select(AiArtwork.id).where(AiArtwork.request_key == token)):
        return
    previous = db.scalars(select(AiArtwork).where(AiArtwork.item_id == item.id,
        AiArtwork.area == area).order_by(AiArtwork.created_at.desc()).limit(1)).first()
    if previous and active(previous):
        raise DesignError('An AI draft is already being generated for this print area.')
    if consent != 'yes' or len(lettering) > 4000 or (bool(lettering.strip()) == (no_text == 'yes')):
        raise DesignError('Confirm the text to print or select the option for a design without text, then confirm draft generation.')
    if len(set(picked)) != len(picked) or any(k not in ctx['photos'] for k in picked):
        raise DesignError('The selected image does not belong to this line item.')
    photos = [ctx['photos'][k][1] for k in picked] + uploaded
    if not 1 <= len(photos) <= 4:
        raise DesignError('Select one to four original customer photos for this print area.')
    for data in uploaded:
        ai_image.raster(data)
    if ctx['size_conflict']:
        raise DesignError('The Teeinblue file dimensions differ from the print area. Check them before generating artwork.')
    if ctx['guide_key'] and (mask or full_canvas == 'yes'):
        raise DesignError('This print area already has a photo mask. Reload the order.')
    if not ctx['guide_key'] and bool(mask) == (full_canvas == 'yes'):
        raise DesignError('Select a PNG mask or confirm that the provider uses the entire canvas.')
    if mask:
        ai_image.mask_alpha(mask, ctx['size'][:2])
    draft_id = uuid.uuid4().hex
    db.add(AiArtwork(id=draft_id, request_key=token, item_id=item.id, area=area, source_hash=source_hash, created_by=actor,
                     width=ctx['size'][0], height=ctx['size'][1], dpi=ctx['size'][2],
                     geometry='photo-layer' if ctx['guide_key'] else 'mask' if mask else 'canvas', status='pending'))
    db.commit()
    tasks.add_task(finish, draft_id, {**ctx['brief'], 'customer_fields_and_exact_text':lettering.strip()},
                   photos, ctx['layout'], mask, ctx['size'], **({'region':ctx['region']} if ctx['guide_key'] else {}))


def finish(token, brief, photos, layout, mask, size, **window):
    # The draft is the only writable record here. Never retry a billed call automatically.
    try:
        content = ai_image.generate(api_key(), brief, photos, layout, mask, size, **window)
        error = ''
    except DesignError as exc:
        content, error = None, str(exc)
    except Exception:
        content, error = None, 'Image generation was interrupted. Check the API request history before retrying.'
    with SessionLocal.begin() as db:
        row = db.get(AiArtwork, token)
        if row and row.status == 'pending':
            row.status = 'failed' if error else 'ready'
            row.message = error
            row.content = content
            if content:
                row.sha256 = hashlib.sha256(content).hexdigest()


def choose(db, order_id, item_id, area, token, version, actor):
    item, ctx = bound_face(db, order_id, item_id, area)
    draft = db.get(AiArtwork, token)
    if (not draft or draft.item_id != item.id or draft.area != area or draft.status != 'ready'
            or draft.source_hash != ctx['snapshot'] or version != review_form_signature(item)):
        raise DesignError('The AI draft or order has changed. Review the current version.')
    row = next((a for a in item.artwork_overrides if a.area == area), None)
    if row and row.object_key == draft.file_key:
        return
    old = row.object_key if row else None
    row = row or ArtworkOverride(item_id=item.id, area=area)
    row.object_key, row.sha256, row.mime = draft.file_key, draft.sha256, 'image/png'
    row.filename, row.created_by, row.size_bytes = f'AI · {area}.png', actor, len(draft.content)
    db.add_all([row, ArtworkFile(object_key=draft.file_key, content=draft.content)])
    record_rework(db, item)
    item.reviewed, item.review_signature, item.reviewed_by = False, '', None
    db.add(Activity(order_id=order_id, actor=str(actor), event='ai_artwork_selected',
                    detail=f'Line item {item.id} · {area} · {draft.id[:12]}'))
    if old and old.startswith(DB_PREFIX):
        delete_artwork(old, db)
    db.commit()
    if old and not old.startswith(DB_PREFIX):
        try:
            delete_artwork(old, db)
        except Exception:
            import logging
            logging.getLogger(__name__).warning('Old artwork cleanup deferred for item %s', item.id)


def selected_are_current(db, item, route):
    for row in item.artwork_overrides:
        match = re.fullmatch(r'database/([0-9a-f]{32})\.png', row.object_key)
        if not match or not (draft := db.get(AiArtwork, match[1])):
            continue
        cards = design_cards(item, route, db.get(DirectSku, item.sku))
        card = next((c for c in cards if c['area'] == row.area), None)
        try:
            if draft.item_id != item.id or draft.area != row.area or draft.source_hash != context(item, route, card, db)['snapshot']:
                return False
        except DesignError:
            return False
    return True
