from app.ui_text import activity_detail, system_error


def test_historical_activity_is_translated_only_for_the_event_that_created_it():
    previous_message = 'Nguồn đơn ghi nhận trạng thái đã thanh toán.'
    assert activity_detail(previous_message, 'payment_observed') == 'The order source marked the order as paid.'
    assert activity_detail(previous_message, 'order_note') == previous_message

    saved_label = 'Dòng 12 · Mặt trước của bé'
    assert activity_detail(saved_label, 'photo_window_registered') == 'Line item 12 · Mặt trước của bé'
    assert activity_detail(saved_label, 'order_note') == saved_label


def test_historical_errors_translate_known_system_messages_and_preserve_provider_text():
    assert system_error('Ảnh PNG vượt quá 12 MB.') == 'The PNG exceeds 12 MB.'
    provider_message = 'Nhà in yêu cầu kiểm tra mã PW-123'
    assert system_error(provider_message) == provider_message


def test_legacy_ui_labels_keep_customer_names_and_custom_keys():
    from app.ui_text import customer_display_name, personalization_label

    assert customer_display_name('Khách hàng') == 'Customer'
    assert customer_display_name('Nguyễn Minh') == 'Nguyễn Minh'
    assert personalization_label('Tên') == 'Name'
    assert personalization_label('Năm') == 'Year'
    assert personalization_label('Pet name') == 'Pet name'
