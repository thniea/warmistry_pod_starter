# Warmistry POD - Product Mapping Quality Review

## Chức năng

Ma trận SKU đang có sẽ hiển thị các thống kê tổng hợp theo các tổ hợp SKU
Teeinblue + biến thể Shopify + 3 nhà in: số mapping đã tạo, chưa tạo,
cần hoàn thiện và đủ trường nội bộ. Các trạng thái chỉ phản ánh SQLite,
KHÔNG chứng minh sản phẩm vật lý tương thích.

Script chạy tổng hợp verify_and_start.ps1 cũng sẽ chạy lệnh kiểm tra chất
lượng các mapping đã lưu một lần, nhưng không gọi API nhà in.

## Kiểm tra nhiều mapping một lần (không cần token)

    python manage.py review_mapping_catalog --limit 100

Lọc riêng SKU và nhà in:

    python manage.py review_mapping_catalog --sku 16301 --provider PRINTIFY

Cột ID trong kết quả chỉ là ID nội bộ của Django.

## Đọc Catalog cho đúng một mapping (tùy chọn, sử dụng token local)

    python manage.py review_mapping_catalog --mapping-id 1 --online

Phải thay số 1 bằng mapping ID trên máy. Có thể xem ở Django Admin hoặc
đọc từ lệnh kiểm tra offline. Lệnh online không chạy theo lô; thiếu ID sẽ
bị từ chối trước khi gọi HTTP.

- Printify: chỉ gọi GET Catalog, Blueprint, Print Provider, Variant, Size
  Guide và Shipping US bằng những mã lưu tại mapping.
- Printway: gọi POST /v3/products/detail theo chức năng đọc catalog.
  Không gọi POST orders/create; cần Product Code và Variant ID hợp lệ.
- Dreamship: chưa có hợp đồng API product variant cụ thể đã được xác minh,
  vì vậy lệnh thông báo cần kiểm tra thủ công, không tự suy đoán.

Các token chỉ nằm ở .env trên máy của người dùng, không in ra màn hình
và không ghi vào GitHub hoặc database.

## Các giới hạn an toàn

Một variant tồn tại trong Catalog KHÔNG khẳng định giống vật liệu Glass,
kích thước 3x3, hình dáng Heart, vùng in, định dạng file hoặc chất lượng
artwork Teeinblue. US shipping profile chỉ là dữ liệu danh mục.
Không bật is_active / is_verified khi chưa kiểm chứng kỹ thuật.
Không xác nhận sản xuất hoặc gửi lại bất kỳ đơn lịch sử nào.

Mọi chức năng này giữ can_send=False. Không có Order Create/Cancel,
Tracking update, email thật hay thay đổi Shopify. Dùng dữ liệu test
trong các Django tests, không gửi đơn thật.

## Chạy kiểm thử

    python manage.py check
    python manage.py makemigrations --check --dry-run
    python manage.py test routing --verbosity 2

Bộ CI sử dụng mocked catalog calls và dữ liệu giả, không cần API token.
