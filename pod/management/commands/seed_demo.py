"""Create synthetic data only; safe to rerun due to get_or_create."""
from decimal import Decimal
from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from pod.models import (
    Customer, ProductCategory, Product, Workshop, WorkshopCapability,
    CustomerOrder, OrderItem, OrderItemDesign, AllocationDecision, FulfillmentOrder,
    FulfillmentOrderItem, ShipmentTracking,
)


class Command(BaseCommand):
    help = 'Tạo dữ liệu mẫu KHÔNG PHẢI đơn hàng thật của Warmistry'

    @transaction.atomic
    def handle(self, *args, **kwargs):
        staff = get_user_model().objects.filter(is_superuser=True).first()
        if not staff:
            raise CommandError('Hãy chạy python manage.py createsuperuser trước.')
        shirts, _ = ProductCategory.objects.get_or_create(code='SHIRT', defaults={'name': 'Áo'})
        mugs, _ = ProductCategory.objects.get_or_create(code='MUG', defaults={'name': 'Cốc'})
        shirt, _ = Product.objects.get_or_create(sku='DEMO-TEE', defaults={'name': 'Áo in theo yêu cầu', 'category': shirts})
        mug, _ = Product.objects.get_or_create(sku='DEMO-MUG', defaults={'name': 'Cốc in theo yêu cầu', 'category': mugs})
        a, _ = Workshop.objects.get_or_create(code='WORKSHOP-A', defaults={'name': 'Xưởng A – demo'})
        b, _ = Workshop.objects.get_or_create(code='WORKSHOP-B', defaults={'name': 'Xưởng B – demo'})
        WorkshopCapability.objects.get_or_create(workshop=a, category=shirts)
        WorkshopCapability.objects.get_or_create(workshop=b, category=mugs)
        customer, _ = Customer.objects.get_or_create(name='Khách hàng Demo', defaults={'email': 'demo@example.test'})
        order, _ = CustomerOrder.objects.get_or_create(order_number='DEMO-ORD-001', defaults={
            'customer': customer, 'customer_name': customer.name, 'customer_email': 'demo@example.test',
            'shipping_address': 'Địa chỉ mô phỏng – không sử dụng giao hàng thực tế',
            'total_amount': Decimal('400000'), 'financial_status': 'SIMULATED_PAID',
        })
        descriptions = [
            ('DEMO-OI-1', shirt, shirts, 'Áo A', Decimal('100000'), a),
            ('DEMO-OI-2', shirt, shirts, 'Áo B', Decimal('100000'), a),
            ('DEMO-OI-3', mug, mugs, 'Cốc C', Decimal('200000'), b),
        ]
        # No real Shopify IDs are assigned to demo records.
        for fake_ref, product, category, title, price, workshop in descriptions:
            item, _ = OrderItem.objects.get_or_create(order=order, product_name=title, defaults={
                'product': product, 'category': category, 'quantity': 1, 'unit_price': price,
            })
            OrderItemDesign.objects.get_or_create(item=item, defaults={
                'confirmed': True, 'file_valid': True,
                'file_url': f'https://example.test/fake-designs/{fake_ref}.png',
            })
            allocation, created = AllocationDecision.objects.get_or_create(
                item=item, status=AllocationDecision.APPROVED, defaults={
                    'proposed_workshop': workshop, 'approved_workshop': workshop,
                    'approved_by': staff, 'approved_at': timezone.now(),
                })
            fulfillment, _ = FulfillmentOrder.objects.get_or_create(
                order=order, workshop=workshop, defaults={'code': 'DEMO-FUL-A' if workshop == a else 'DEMO-FUL-B'}
            )
            FulfillmentOrderItem.objects.get_or_create(fulfillment=fulfillment, item=item)
            ShipmentTracking.objects.get_or_create(fulfillment=fulfillment, defaults={
                'tracking_code': 'DEMO-TRACK-A' if workshop == a else 'DEMO-TRACK-B',
            })
        self.stdout.write(self.style.SUCCESS('Đã tạo dữ liệu mẫu: 1 đơn gốc / 3 dòng / 2 xưởng / 2 đơn Fulfillment / 2 tracking.'))
