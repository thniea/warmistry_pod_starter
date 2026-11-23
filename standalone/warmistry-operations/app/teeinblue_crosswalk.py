"""Read-only crosswalk verification for Teeinblue campaign SKU to Product Base variant.

Does not use or infer Printway's supplier-specific Variant ID. Teeinblue's
Provider/Catalog values are not exposed by the verified MCP product methods,
so those can only be manual, human-reviewed evidence.
"""
from __future__ import annotations
import re
from .teeinblue_mcp import (
    TeeinblueMCP, TeeinblueMCPError, _list_data, _single_product,
)
from .config import settings

def parse_shopify_campaign_sku(value):
    """Only parse Teeinblue SKU when it matches the exact known campaign shape."""
    match=re.fullmatch(r'4nv_(\d{1,15})_(\d{1,15})',str(value or '').strip(),re.I)
    if not match:return None
    return {'campaign_id':match.group(1),'tib_variant_id':match.group(2)}

def verify_campaign_variant(
    *, title, campaign_sku, fulfilled_sku, expected_areas,
    client=None, maximum_candidates=18,
):
    parsed=parse_shopify_campaign_sku(campaign_sku)
    if not parsed:
        return {'status':'unsupported_shopify_sku_pattern'}
    if not settings.teeinblue_mcp_token or not settings.teeinblue_mcp_url:
        return {'status':'mcp_not_configured'}
    if not isinstance(expected_areas,dict) or not expected_areas:
        return {'status':'no_expected_printareas'}
    api=TeeinblueMCP(client)
    try:
        api.initialize()
        tools=api.discovery()
        if not all(tool in tools for tool in
                   ('list-products-tool','get-product-tool','list-product-variants-tool','list-printareas-tool')):
            return {'status':'missing_read_tools'}
        response=api.call('list-products-tool',{'search':title,'page':1,'per_page':60})
        hits=_list_data(response,'products')
        # Only the exact Product Base title in the merchant screenshot is eligible.
        candidates=[x for x in hits if
                    str(x.get('title') or '').strip().casefold()==title.strip().casefold()]
        if not candidates:
            return {'status':'product_title_not_found','candidate_count':0}
        if len(candidates)>maximum_candidates:
            return {'status':'too_many_product_candidates','candidate_count':len(candidates)}
        matches=[];errors=0
        for item in candidates:
            product_id=item.get('id')
            if not (isinstance(product_id,int) and product_id>0):
                continue
            try:
                detail=_single_product(api.call('get-product-tool',{'product_id':product_id}))
                variants=_list_data(api.call('list-product-variants-tool',{'product_id':product_id}),'variants')
                if not variants:
                    variants=[v for v in detail.get('variants',[]) if isinstance(v,dict)]
            except TeeinblueMCPError:
                errors+=1;continue
            if str(detail.get('id'))!=str(product_id):
                errors+=1;continue
            verified=[v for v in variants
                 if str(v.get('id') or '')==parsed['tib_variant_id']
                 and str(v.get('sku') or '').strip()==str(fulfilled_sku)]
            if len(verified)!=1:continue
            try:
                areas=_list_data(api.call('list-printareas-tool',
                               {'product_id':product_id}),'printareas')
            except TeeinblueMCPError:
                errors+=1;continue
            area_matches={}
            for key, spec in expected_areas.items():
                if not isinstance(spec,dict) or not str(spec.get('id','')).isdigit():
                    continue
                candidates_a=[v for v in areas if
                    str(v.get('id') or '')==str(spec['id'])]
                if len(candidates_a)!=1:
                    area_matches[key]=False;continue
                a=candidates_a[0]
                area_matches[key]=(
                    str(a.get('name') or a.get('position') or '')==key
                    and str(a.get('width') or '')==str(spec.get('width'))
                    and str(a.get('height') or '')==str(spec.get('height'))
                )
            if all(area_matches.values()) and len(area_matches)==len(expected_areas):
                matches.append({'product_base_id':product_id,
                    'variant_id':int(parsed['tib_variant_id']),
                    'fulfilled_sku_matches':True,
                    'verified_printareas':sorted(area_matches.keys())})
        if len(matches)==1 and not errors:
            return {'status':'linked_product_base_verified',**matches[0],
                    'matching_products':1, 'checked_products':len(candidates)}
        if len(matches)>1:
            return {'status':'ambiguous_variant_multiple_product_bases',
                    'matching_products':len(matches)}
        if errors:
            return {'status':'incomplete_validation','failed_candidates':errors,
                    'matching_products':len(matches)}
        return {'status':'variant_or_printareas_do_not_match',
                'matching_products':0,'checked_products':len(candidates)}
    finally:
        api.close()
