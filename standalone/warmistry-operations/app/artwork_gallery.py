"""Build the per-area view using the same print-area keys as dispatch."""
from collections import defaultdict
import re
from .ingestion import obj, safe_http_url
from .providers import artwork_area


def edit_lock(item, order):
    if order.cancelled or item.remaining < 1 or order.fulfillment == 'FULFILLED':
        return 'Đơn đã hủy hoặc dòng sản phẩm đã hoàn tất.'
    if (order.teeinblue_fulfillment and order.teeinblue_fulfillment.blocks_dispatch
            or any(job.status != 'ready' for job in order.jobs)):
        return 'Đơn đã vào quy trình xử lý của xưởng. File in đã khóa để đối soát.'
    return ''


def design_cards(item, route, mapping):
    sources = defaultdict(list)
    unnamed = []
    unresolved = []
    for data in obj(item.designs_json, []):
        if not isinstance(data, dict) or not safe_http_url(data.get('url')):
            continue
        area = artwork_area(data.get('key'))
        if area is None:
            unresolved.append(data)
        elif not area:
            unnamed.append(data)
        elif data not in sources[area]:
            sources[area].append(data)
    if len(unnamed) == 1:
        sources[item.printarea_key or 'front'].append(unnamed.pop())
    overrides = {row.area: row for row in item.artwork_overrides}
    specs = {artwork_area(a[1]): a for a in (route or {}).get('print_areas', []) if len(a) >= 6}
    approved = obj(mapping.printarea_keys_json, []) if mapping and mapping.confirmed and mapping.provider == item.provider else []
    areas = set(sources) | set(overrides) | set(approved) | set(specs)
    if not areas and not unnamed and item.printarea_key:
        areas.add(item.printarea_key)
    cards = []
    for area in sorted(filter(None, areas), key=lambda k: (k not in ('front', 'back'), k != 'front', k)):
        originals = sources.get(area, [])
        replacement = overrides.get(area)
        spec = specs.get(area)
        editable_area = bool(re.fullmatch(r'[a-z0-9_-]{1,40}', area))
        cards.append(dict(area=area, label={'front':'Mặt trước','back':'Mặt sau'}.get(area,area),
                          spec=spec, originals=originals, replacement=replacement, can_upload=editable_area,
                          raw_key=spec[1] if spec else next((r['key'] for r in originals),area)))
    for data in [*unnamed, *unresolved]:
        cards.append(dict(area='',label='File chưa xác định mặt in',spec=None, originals=[data],
                          replacement=None,can_upload=False,raw_key=data.get('key','')))
    return cards
