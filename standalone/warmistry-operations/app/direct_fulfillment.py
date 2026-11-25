"""Preflight for direct print-provider orders. No supplier API calls or side effects.

Supplier payloads must never be based on Teeinblue variant IDs alone. Printway
requires separately verified supplier SKU, supplier variant and factory location.
"""
from __future__ import annotations
import os,re
from sqlalchemy import select
from .models import Order,Item,Job,DirectSku
from .ingestion import obj,signature,shipping_phone
from .providers import ProviderError,validated_artworks
from .source_routing import get_routes, source_for, observed_providers
from .config import settings
from .ai_artwork import selected_are_current

PROVIDERS=('printway','dreamship')

def live_dispatch_enabled():
    return os.getenv('ENABLE_LIVE_DISPATCH','false').lower()=='true' and not settings.provider_test_mode

def check(order:Order, provider:str, db):
    errors=[];notices=[];rows=[]
    if provider not in PROVIDERS:
        return {'ok':False,'errors':['Xưởng không hợp lệ'],'notices':[],'items':[],'live_enabled':False}
    if not order.dispatch_reference:errors.append('Thiếu mã đơn Shopify để gửi xưởng.')
    if order.cancelled:errors.append('Đơn đã hủy')
    if order.payment!='PAID':errors.append('Đơn chưa được xác nhận thanh toán đầy đủ')
    if order.fulfillment not in ('UNFULFILLED',''):
        errors.append('Đơn có trạng thái fulfillment khác UNFULFILLED: phải kiểm tra nguy cơ gửi trùng')
    observation=order.teeinblue_fulfillment
    if observation and observation.blocks_dispatch:
        errors.append('Teeinblue ghi nhận đơn đang gửi, đã được xử lý hoặc cần đối soát trước khi gửi')
    shipping=obj(order.shipping_json,{})
    if not isinstance(shipping,dict):shipping={}
    for key in ('address1','city','zip'):
        if not shipping.get(key):errors.append('Thiếu địa chỉ: '+key)
    if not (shipping.get('countryCodeV2') or shipping.get('country_code') or shipping.get('country')):
        errors.append('Thiếu mã quốc gia giao hàng')
    lines=[i for i in order.items if i.provider==provider and i.remaining>0]
    if not lines:errors.append('Không có dòng sản phẩm đã phân xưởng '+provider)
    jobs=db.scalars(select(Job).where(Job.order_id==order.id,Job.provider==provider)).all()
    if any(j.status!='ready' for j in jobs):
        errors.append('Đã có lệnh gửi đến xưởng hoặc đang chờ đối soát: chặn gửi trùng')
    if any(j.needs_attention for j in jobs):
        errors.append('Lệnh xưởng cần đối soát')
    observed = observed_providers(order)
    for item in lines:
        start = len(errors)
        row={'sku':item.sku,'item_id':item.id,'artwork_keys':[],'reviewed':item.reviewed}
        hint=(item.provider_hint or '').strip().lower()
        route=source_for(get_routes(db),item.sku)
        if not selected_are_current(db, item, route):
            errors.append('Bản AI đã chọn khác dữ liệu nguồn. Hãy tạo lại hoặc chọn bản Teeinblue.')
        if route and (route.get('changed') or route['provider']!=provider):
            errors.append('SKU '+item.sku+': Product Base Teeinblue khác mapping, cần đối soát.')
        if (hint and hint!=provider) or (observed.get(item.id) and observed[item.id]!=provider):
            errors.append('SKU '+item.sku+': Xưởng từ nguồn đơn khác mapping đã chọn, cần đối soát.')
        if item.remaining<1:errors.append('Sản phẩm không có số lượng cần gửi')
        try:arts=validated_artworks(item)
        except ProviderError as exc:
            errors.append('SKU '+item.sku+': '+str(exc));arts={}
        row['artwork_keys']=sorted(arts.keys())
        if provider=='printify':
            if not (item.blueprint_id.isdigit() and item.print_provider_id.isdigit()
                    and item.variant_id.isdigit()):
                errors.append('SKU '+item.sku+': Thiếu Printify Blueprint, Print Provider hoặc Variant ID')
        elif provider=='dreamship':
            mapping=db.get(DirectSku,item.sku) if item.sku else None
            if not mapping or not mapping.confirmed or mapping.provider!='dreamship':
                errors.append('SKU '+item.sku+': Chưa duyệt SKU mapping Dreamship trực tiếp')
            else:
                if not item.variant_id.isdigit() or item.variant_id!=mapping.provider_variant_id:
                    errors.append('SKU '+item.sku+': Dreamship Item Variant ID chưa khớp mapping xác minh')
                expected=obj(mapping.printarea_keys_json,[])
                if not isinstance(expected,list) or not expected or set(expected)!=set(arts):
                    errors.append('SKU '+item.sku+': Dreamship print areas chưa khớp mapping đã duyệt')
        elif provider=='printway':
            mapping=db.get(DirectSku,item.sku) if item.sku else None
            if not mapping or not mapping.confirmed or mapping.provider!='printway':
                errors.append('SKU '+item.sku+': Chưa duyệt SKU mapping Printway trực tiếp')
            else:
                if not (mapping.fulfilled_sku and mapping.provider_variant_id and
                        mapping.maker_location):
                    errors.append('SKU '+item.sku+': Thiếu Fulfilled SKU, Printway Variant ID hoặc vị trí sản xuất')
                if item.variant_id!=mapping.provider_variant_id:
                    errors.append('SKU '+item.sku+': Variant ID trên đơn khác mã Printway đã xác minh')
                expected=obj(mapping.printarea_keys_json,[])
                if not isinstance(expected,list) or not expected:
                    errors.append('SKU '+item.sku+': Chưa cấu hình vùng in Printway')
                elif set(expected)!=set(arts):
                    errors.append('SKU '+item.sku+': File in phải đúng các mặt '+', '.join(expected))
        row['mapping_ok'] = len(errors) == start
        if not item.reviewed or item.review_signature!=signature(item):
            errors.append('SKU '+item.sku+': Chưa duyệt file/mapping hiện tại')
        rows.append(row)
    if provider=='printify':
        notices.append('Printify shop có thể bật auto-approval: đơn mới có nguy cơ được sản xuất tự động.')
        if not (settings.printify_token and settings.printify_shop_id):
            errors.append('Chưa có Printify API token / Shop ID trên Web Service')
        if not settings.provider_test_mode and os.getenv('PRINTIFY_MANUAL_APPROVAL_CONFIRMED','').lower()!='true':
            errors.append('Chưa xác nhận Printify Order Approval đã chuyển sang Manual')
    if provider=='printway':
        notices.append('Printway: tạo đơn có thể kích hoạt auto-charge nếu cấu hình tài khoản cho phép.')
        if not settings.printway_token:
            errors.append('Chưa cấu hình Printway API token trực tiếp trên Web Service')
        from .providers import Printway
        try:Printway.configured_path('PRINTWAY_CREATE_PATH')
        except ProviderError:
            errors.append('Chưa xác nhận chính xác Printway V3 Create Order path')
    if provider=='dreamship':
        if not settings.dreamship_token:
            errors.append('Chưa có Dreamship API token trực tiếp trên Web Service')
        if settings.provider_test_mode:
            notices.append('Dreamship: chỉ tạo test_order=true, không tính phí hoặc sản xuất.')
    if not settings.provider_test_mode and not live_dispatch_enabled():
        notices.append('Chưa mở khóa gửi đơn thật: ENABLE_LIVE_DISPATCH=false')
    if settings.provider_test_mode and provider!='dreamship':
        notices.append('Chế độ thử nghiệm: Printway không tạo đơn.')
    return {'ok':not errors,'errors':errors,'notices':notices,'items':rows,
            'has_shipping_phone':bool(shipping_phone(shipping)),
            'live_enabled':live_dispatch_enabled(),
            'test_mode':settings.provider_test_mode,'provider':provider,'order_id':order.id}
