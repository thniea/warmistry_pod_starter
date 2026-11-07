# Warmistry POD Phase 2 — Đối soát trước khi đổi nhà in thật

**Trạng thái:** Đã xây dựng bước kiểm tra an toàn (*read-only*). Không có nút Send thật, không tạo đơn ở Printify/Dreamship/Printway và không gửi email thật.

## Nghiệp vụ đúng

- Khi xuất bản sản phẩm trên Teeinblue, người quản trị đã chọn Product Base và nhà in mặc định.
- Django **không tự phân xưởng lại từ đầu**: chỉ ghi nhận lựa chọn nhà in thay thế cho **đơn/dòng hàng cụ thể**.
- Shopify `UNFULFILLED` **không có nghĩa** Teeinblue chưa gửi đơn sang nhà in.
- Khi đơn đã được gửi: không gửi nhà in B nếu chưa xác minh việc hủy/dừng ở nhà in A thành công; tránh sản xuất/tính phí hai lần.
- Một đơn gốc trả một lần trên Shopify; dòng thuộc cùng xưởng có thể gộp vào một Fulfillment, nhưng xưởng có thể xuất nhiều kiện/tracking.
- Tracking và email chỉ cập nhật sau khi nhận chứng cứ thực tế từ provider, không sử dụng `SIM-TRACK-...`.

## Các lệnh đã có

### 1. Đối soát một đơn trong Shopify Staging (không đọc PII)

```powershell
python manage.py preflight_shopify_staging --order WIT1001
```

Xác định trạng thái thanh toán, Fulfillment trên Shopify và số dòng có SKU/link thiết kế. Đơn `#WIT1001` là **đơn đã giao**, vì vậy phải chặn tái gửi.

### 2. Đối soát một CustomerOrder đã nhập vào Django

```powershell
python manage.py preflight_real_order --order WIT1001 --provider DREAMSHIP
```

Không có CustomerOrder thì chỉ báo thiếu đơn. **Không tạo CustomerOrder hay nhập PII tự động**. Báo cáo luôn chặn Send thật ở Phase 2, cho đến khi xác minh được tình trạng Teeinblue/nhà in gốc và hoàn thiện adapter chống gửi trùng.

### 3. Tìm đơn Dreamship bằng reference_id

```powershell
python manage.py check_dreamship_reference --reference-id WM-TEST-REFERENCE
```

Chỉ gọi `GET https://api.dreamship.com/v1/orders/?reference_id=...`. Nếu tìm thấy đơn khớp thì in trạng thái; **0 kết quả KHÔNG chứng minh nhà in chưa nhận đơn** vì Teeinblue có thể dùng mã tham chiếu khác. Không gửi bất kỳ POST nào.

### 4. Kiểm tra Teeinblue Merchant Public API (chưa bắt buộc)

Tài liệu chính thức: https://support.teeinblue.com/en/article/public-api-to-retrieve-teeinblue-data-1e3y72c/

1. Teeinblue → **Extras → Integrations → Teeinblue API keys** → Create API key với quyền *orders:read*, nếu tài khoản hiển thị quyền tương ứng.
2. Không đăng API key lên GitHub, không gửi ảnh hiển thị key hoặc URL webhook token.
3. Trong Teeinblue **seller API Docs** phải xác minh chính xác URL GET tra cứu đơn theo Shopify ID; **không dùng nhầm Teeinblue Print Partner API** (đây là API dành cho nhà in).
4. Sau khi đã xác minh endpoint, lưu local `.env`:

```dotenv
TEEINBLUE_API_KEY=<khóa-riêng-của-bạn>
TEEINBLUE_ORDER_GET_URL_TEMPLATE=https://api.teeinblue.com/openapi/v1/<duong-dan-theo-tai-lieu>/{order_id}?shop={shop}
```

**Quan trọng:** URL trên chỉ là chỗ giữ chỗ để bạn thế bằng endpoint seller thực tế xác nhận trong tài liệu, **không phải URL API có thể chạy ngay**.

Chạy:
```powershell
python manage.py inspect_teeinblue_order --order WIT1001
```

Lệnh chỉ GET tới đúng host HTTPS `api.teeinblue.com` và in **số trường cấp đầu** trong JSON; chưa đọc/diễn giải trạng thái gửi vì schema chưa được nhóm xác minh. Chưa được dùng kết quả thành công để mở Send thật.

## Điều kiện phải hoàn thành trước khi gửi đơn thật

- [ ] Đơn Shopify đã thanh toán; không Fulfilled; tình trạng sản xuất ở Teeinblue và nhà in gốc đã đối soát.
- [ ] Nếu đã gửi xưởng A, xác nhận hủy/dừng tại A qua API hoặc phản hồi hợp lệ trước khi chuyển B.
- [ ] Có SKU/Variant/Print Area/print-ready artwork đúng kỹ thuật cho xưởng B; mapping được phê duyệt.
- [ ] Địa chỉ giao nhận hợp lệ cho khu vực ship (Warmistry bán chủ yếu tại Mỹ).
- [ ] Có cơ chế gửi một lần, idempotency và đối soát theo provider reference, kể cả request timeout.
- [ ] Có provider adapter riêng (Dreamship, Printify, Printway) và kiểm thử test_order phù hợp.
- [ ] Khi provider phát sinh tracking thật, cập nhật về Shopify qua Fulfillment API theo đúng fulfillment order và kiểm soát thông báo trùng.

## Quy trình nhóm thực hiện

- GitHub Desktop → Fetch/Pull.
- Tại dự án có `manage.py`, dùng:
```powershell
python manage.py check
python manage.py test routing
python manage.py preflight_shopify_staging --order WIT1001
python manage.py runserver
```
- Mở `http://127.0.0.1:8000/routing/`, xem trang đơn Shopify thật đã nhập (nếu có) để xem ba bảng điều kiện của Printify/Dreamship/Printway. Nút Send thật vẫn bị vô hiệu.
- Không cần migration trong gói Phase 2 này; model hiện hữu chưa bị sửa.

## Chứng cứ xác minh API

- Teeinblue Merchant Public API có quyền truy xuất dữ liệu Order và Fulfillment, song cần kiểm tra chính xác endpoint và schema người bán: https://support.teeinblue.com/en/article/public-api-to-retrieve-teeinblue-data-1e3y72c/
- Teeinblue API Print Partner **khác với** Merchant API: https://teeinblue-api.gitbook.io/teeinblue-api-docs
- Dreamship Orders GET và filter `reference_id`: https://docs.dreamship.com/reference/listorders
- Dreamship POST `test_order=true` không tính phí/không Fulfill, nhưng vẫn tạo bản ghi TEST trên Dreamship; **không được gọi tự động** trong bản này: https://docs.dreamship.com/reference/createorder
