document.querySelectorAll('.release-confirm').forEach(form => {
  const button = form.querySelector('button[type="submit"]');
  const originalLabel = button.textContent;

  form.addEventListener('submit', event => {
    if (button.disabled) {
      event.preventDefault();
      return;
    }

    const provider = form.dataset.provider;
    const message = form.dataset.test === 'true'
      ? `Xác nhận gửi đơn thử đến ${provider}?`
      : `Xác nhận gửi đơn sản xuất đến ${provider}? Xưởng có thể tính phí sản xuất.`;
    if (!window.confirm(message)) {
      event.preventDefault();
      return;
    }

    button.disabled = true;
    button.textContent = 'Đang gửi đến xưởng…';
  });

  window.addEventListener('pageshow', event => {
    if (event.persisted && button.textContent !== originalLabel) {
      button.disabled = false;
      button.textContent = originalLabel;
    }
  });
});

document.querySelectorAll('[data-artwork-image]').forEach(image => {
  const card = image.closest('.artwork-card');
  const showSize = () => {
    const loaded = image.naturalWidth > 0;
    card.querySelector('[data-artwork-size]').textContent = loaded
      ? image.naturalWidth + ' × ' + image.naturalHeight + ' px'
      : 'Chưa đọc được kích thước';
    image.hidden = !loaded;
    card.querySelector('.artwork-error').hidden = loaded;
  };
  image.addEventListener('load', showSize);
  image.addEventListener('error', showSize);
  if (image.complete) showSize();
});

document.querySelectorAll('.artwork-picker').forEach(form => {
  const input = form.querySelector('input[type=file]');
  const preview = form.querySelector('.artwork-local');
  const image = preview.querySelector('img');
  const message = preview.querySelector('small');
  let objectUrl;
  input.addEventListener('change', () => {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    const file = input.files[0];
    input.setCustomValidity('');
    preview.hidden = !file;
    if (!file) return;
    const invalid = file.size > 12 * 1024 * 1024;
    image.hidden = invalid;
    if (invalid) {
      message.textContent = 'File vượt quá 12 MB.';
      input.setCustomValidity(message.textContent);
      return;
    }
    message.textContent = 'Đang đọc file mới…';
    objectUrl = URL.createObjectURL(file);
    image.src = objectUrl;
  });
  image.addEventListener('load', () => {
    message.textContent = 'File vừa chọn · ' + image.naturalWidth + ' × ' + image.naturalHeight + ' px';
  });
  image.addEventListener('error', () => {
    message.textContent = 'Không đọc được ảnh. Vui lòng chọn PNG hoặc JPG.';
    input.setCustomValidity(message.textContent);
  });
});

document.querySelectorAll('[data-copy-tracking]').forEach(button => {
  const details = button.closest('.usps-details');
  const number = details.querySelector('code');
  const result = details.querySelector('.copy-result');
  button.hidden = false;
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(number.textContent);
      result.textContent = 'Đã sao chép mã';
    } catch {
      const range = document.createRange();
      range.selectNodeContents(number);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      result.textContent = 'Hãy sao chép mã đã chọn.';
    }
  });
});
