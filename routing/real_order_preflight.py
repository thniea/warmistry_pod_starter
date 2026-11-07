"""Readiness checks before changing an actual POD fulfillment provider.

This module only reads the local Django database. It never sends orders or
infers that Shopify unfulfilled means Teeinblue has not already submitted.
"""
from dataclasses import dataclass

from pod.models import FulfillmentOrderItem, OrderItem, CustomerOrder
from shopify_staging.models import ShopifyOrderStaging
from .services import eligible_mappings, original_provider_for, source_sku


@dataclass(frozen=True)
class Readiness:
    order_id: int
    order_number: str
    target_code: str
    blockers: tuple[str, ...]
    notices: tuple[str, ...]
    checked_line_count: int

    @property
    def ready_to_send(self) -> bool:
        # External Teeinblue cancellation confirmation + provider adapter and
        # idempotency must be reviewed before live sending can ever be enabled.
        return False


def check_order_readiness(order: CustomerOrder, target_code: str) -> Readiness:
    target_code = (target_code or "").upper().strip()
    blockers = []
    notices = []
    items = list(
        OrderItem.objects.filter(order=order).select_related("product", "category")
    )
    if not items:
        blockers.append("Đơn chưa có dòng sản phẩm trong Django.")

    if not order.shopify_order_gid:
        blockers.append("Đơn không có Shopify Order GID; không phải đơn Shopify đã đối chiếu.")
    if order.order_number.startswith("DEMO-") or order.financial_status.startswith("SIMULATED"):
        blockers.append("Dữ liệu demo không được gửi thật.")
    if order.financial_status.upper() not in {"PAID", "PARTIALLY_PAID"}:
        blockers.append("Thanh toán chưa được xác nhận hợp lệ để sản xuất.")
    if order.fulfillments.exists() or FulfillmentOrderItem.objects.filter(item__order=order).exists():
        blockers.append("Đã có Fulfillment trong Django; cần kiểm tra trước khi đổi xưởng.")
    if order.provider_attempts.exists():
        blockers.append("Đã có lượt gửi nhà in; phải đối soát và chống gửi lại.")
    stage = ShopifyOrderStaging.objects.filter(
        shopify_order_gid=order.shopify_order_gid
    ).first() if order.shopify_order_gid else None
    if not stage:
        blockers.append("Chưa có bản đối chiếu trạng thái Shopify Staging.")
    else:
        if stage.fulfillment_status.upper() not in ("UNFULFILLED", "NOT_FULFILLED"):
            blockers.append(
                f"Trạng thái Shopify chưa đủ điều kiện đổi tự động: "
                f"{stage.fulfillment_status or 'không rõ'}."
            )
        if stage.financial_status.upper() != "PAID":
            blockers.append("Dữ liệu thanh toán giữa Shopify và Django chưa xác minh khớp.")

    if target_code not in {"PRINTIFY", "DREAMSHIP", "PRINTWAY"}:
        blockers.append("Nhà in đích phải là Printify, Dreamship hoặc Printway.")

    for item in items:
        label = f"Dòng {item.pk}"
        if not source_sku(item):
            blockers.append(f"{label}: chưa có SKU nguồn đối chiếu với Teeinblue.")
        mappings = list(eligible_mappings(item).filter(provider__code=target_code))
        if len(mappings) != 1:
            blockers.append(f"{label}: chưa có đúng một mapping nhà in {target_code} đã xác minh.")
        defaults = list(eligible_mappings(item).filter(is_default=True)[:2])
        if len(defaults) != 1:
            blockers.append(
                f"{label}: chưa xác minh chính xác một nhà in gốc của Product Base."
            )
        elif defaults[0].provider.code == target_code:
            notices.append(f"{label}: nhà in đích giống xưởng mặc định đã xác minh.")
        try:
            design = item.design
        except OrderItem.design.RelatedObjectDoesNotExist:
            design = None
        if not design or not (design.confirmed and design.file_valid and design.file_url):
            blockers.append(f"{label}: thiếu file in được kiểm tra và xác nhận.")
        if item.quantity < 1:
            blockers.append(f"{label}: số lượng không hợp lệ.")

    # Even if the local checks appear good, Shopify status does NOT prove the
    # original provider has not been sent via Teeinblue.
    blockers.append(
        "Chưa xác minh trạng thái gửi/hủy nhà in gốc trực tiếp từ Teeinblue. "
        "Shopify UNFULFILLED không chứng minh đơn chưa vào sản xuất."
    )
    blockers.append(
        "Chưa bật provider live adapter, khóa idempotency trên API và cơ chế "
        "xác nhận hủy đơn cũ. Bản này chỉ có chế độ mô phỏng."
    )
    notices.append(
        "Báo cáo không in thông tin cá nhân và không gửi API tạo đơn."
    )
    return Readiness(
        order_id=order.pk,
        order_number=order.order_number,
        target_code=target_code,
        blockers=tuple(blockers),
        notices=tuple(notices),
        checked_line_count=len(items),
    )
