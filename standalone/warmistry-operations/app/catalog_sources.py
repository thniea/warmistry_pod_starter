"""Public supplier catalog presentation. Read-only enrichment never supplies fulfillment identifiers."""
from functools import lru_cache, wraps
import json
from pathlib import Path
import re
from threading import Lock
from time import monotonic

import httpx

from .catalog_display import presentation


def cached_catalog(fetch):
    cache = {}
    refresh_at = 0
    lock = Lock()

    @wraps(fetch)
    def cached():
        nonlocal cache, refresh_at
        with lock:
            if monotonic() >= refresh_at:
                try:
                    current = fetch()
                    if not current:
                        raise ValueError('Empty catalog metadata')
                    cache = current
                    refresh_at = monotonic() + 3600
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    refresh_at = monotonic() + 60
            return cache
    return cached


@lru_cache(maxsize=1)
def merchize_reference():
    """Supplier photos and storefront collection memberships verified against product SKUs."""
    path = Path(__file__).with_name('merchize_catalog_media.json')
    return {sku:dict(image=image,categories=categories,link='https://merchize.com/product/'+slug+'/')
            for sku,(image,categories,slug) in json.loads(path.read_text()).items()}


@cached_catalog
def merchize_storefront():
    # The public store publishes photographs even when the account API only supplies variant identifiers.
    response = httpx.get('https://merchize.com/products/products-v2.json/', params={'limit':2000},
                         headers={'Accept':'application/json'}, timeout=6, follow_redirects=False)
    response.raise_for_status()
    reference = merchize_reference()
    result = {}
    for p in response.json()['products']:
        if not isinstance(p,dict) or not p.get('sku'):
            continue
        visual = presentation(p, '')
        slug = p.get('slug', '')
        url = 'https://merchize.com/product/'+slug+'/' if re.fullmatch(r'[a-z0-9_-]+',slug or '') else ''
        result[p['sku']] = dict(image=visual['image'],categories=visual['categories'] or reference.get(p['sku'],{}).get('categories',[]),link=url)
    return result


def printway_memberships(html):
    """Read Printway's category tree and join its productTypes to the authenticated product _id."""
    lookup = {}
    decoder = json.JSONDecoder()
    for segment in re.finditer(r'self\.__next_f\.push\((\[.*?\])\)</script>', html, re.S):
        chunk = json.loads(segment[1])
        if len(chunk)<2 or not isinstance(chunk[1],str):
            continue
        for match in re.finditer(r'"categories":\s*(?=\[)', chunk[1]):
            categories, _ = decoder.raw_decode(chunk[1][match.end():])
            pending = list(categories)
            while pending:
                node = pending.pop()
                if not isinstance(node,dict) or node.get('isDeleted') or not node.get('name'):
                    continue
                pending.extend(node.get('subCategories') or [])
                for key in node.get('productTypes') or []:
                    if isinstance(key,str):
                        lookup.setdefault(key,set()).add(node['name'])
    return {key:sorted(names) for key,names in lookup.items()}


@cached_catalog
def printway_collections():
    response = httpx.get('https://printway.io/en/all-products',timeout=6,follow_redirects=False)
    response.raise_for_status()
    return printway_memberships(response.text)
