# WARMISTRY · Quyết định triển khai và phụ lục BRD/RTM

Repo private đối chiếu theo Repository.pdf là `thniea/warmistry_pod_starter`. Tên `thniea/warmistry_pod` trả HTTP 404 qua kết nối GitHub. Baseline được lấy theo commit `142888e4d565746e5525498342e3719646a74528`. Repo đã có app routing, staging đọc Shopify và nhiều chức năng đối soát nhà in, vượt phạm vi mô tả từ Sprint 3. Dùng cơ sở dữ liệu SQLite mới, giữ migrations gốc và thêm migration mới cho receipt webhook và liên kết thiết kế demo. CSDL vận hành chưa được truy cập.

| Hồ sơ | Áp dụng trong bản hiện hành |
|---|---|
| Business Case, Charter/Gantt, BRD, Backlog | Giữ mục tiêu BO01–BO08, phạm vi học phần và kiểm soát ngoại lệ. Kiến trúc Shopify Dev Store, Teeinblue, Django theo quyết định 19/11. |
| BPMN, BFD, DFD, Design review | Nhân viên duyệt file và xưởng trước gửi. Có nhánh thiếu file, lỗi SKU, không xưởng, sai tracking. D3 khách hàng và D4 hồ sơ xưởng theo Data dictionary. Chưa vẽ lại bộ DFD. |
| RTM, Wireframe, Architecture | Truy vết bằng nhóm yêu cầu hiện hành ở bảng dưới. UI-01/02 dùng chung trang và UI-03/04/05/06 dùng chung chi tiết đơn. WS-01/02 là trang riêng cho xưởng. |
| ERD, Data dictionary, Repository, Skeleton, Database migration | Tái sử dụng CustomerOrder, OrderItem, OrderItemDesign, AllocationDecision, FulfillmentOrder, ShipmentTracking, EmailLog và hai bảng staging. Snapshot Shopify và các bảng Routing hiện có được giữ nguyên. |

| Yêu cầu hiện hành | Phần thực thi | UAT |
|---|---|---|
| S01–S08 | Dev Store, storefront, campaign và checkout | TC01–02 chờ xác thực |
| I01–I09 | Webhook test-only, receipt sự kiện, staging, fixture và đối soát | TC03–05, TC18, TC20. Kết nối Dev Store và đồng bộ file thật còn chờ |
| D01–D09 | Tổng quan, import, duyệt file, đề xuất theo SKU/variant, duyệt xưởng, dispatch theo nhóm | TC06–10, TC17, TC21 |
| D10–D12 | Phân quyền xưởng, sản xuất, tracking, email demo và cấu hình SMTP tùy chọn | TC11–16, TC19 |
| D13 và NFR | Tìm kiếm, history theo item, xác thực và CSRF. KPI thời gian và người dùng chờ UAT | TC19–22 |

Demo dùng SKU Áo, Cốc, Túi. Xưởng A/B là mặc định của hai sản phẩm trong fixture. C/D là phương án dự phòng lần lượt. E xử lý túi. Ưu tiên xưởng Active có mapping đã xác minh và đúng loại. Nếu nhiều phương án hợp lệ, hiện xưởng mặc định trước, sau đó theo mã. Cờ active của model hiện tại đại diện cho trạng thái khả dụng.

Hình in demo được tạo từ mã thiết kế và SKU, lưu liên kết theo staging line. Tài khoản xưởng chỉ mở file sau khi được giao đúng fulfillment. Dữ liệu fixture không dùng tài khoản khách thật hoặc đường dẫn file bên ngoài. Email mặc định có trạng thái Simulated và không kết nối SMTP.
