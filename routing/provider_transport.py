"""Production provider write barrier.

No provider write transport is implemented. Do not add HTTP POST order creation
or use credentials from this module. The explicit kill switch protects every
future UI/CLI caller regardless of environment flags.
"""


class ProductionDispatchDisabled(RuntimeError):
    pass


def submit_provider_order(*args, **kwargs):
    raise ProductionDispatchDisabled(
        "Live Provider Order Create đã bị khóa trong Warmistry POD MVP. "
        "Phải xác minh hủy đơn gốc, file in, catalog, địa chỉ, idempotency "
        "và được phê duyệt trước khi triển khai gateway ghi thật."
    )


def cancel_provider_order(*args, **kwargs):
    raise ProductionDispatchDisabled(
        "Live Provider Cancel bị khóa; không thể xác nhận hủy xưởng qua mô phỏng."
    )


def update_shopify_fulfillment(*args, **kwargs):
    raise ProductionDispatchDisabled(
        "Live Shopify Fulfillment Update bị khóa; không dùng tracking giả."
    )
