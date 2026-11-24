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

function showArtworkSizes(container) {
  container.querySelectorAll('[data-artwork-image]').forEach(image => {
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
}
showArtworkSizes(document);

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

const orderBoard = document.querySelector('.orders-board');
if (orderBoard) {
  const dialog = document.querySelector('.order-drawer');
  const body = dialog.querySelector('[data-drawer-body]');
  const close = dialog.querySelector('[data-close-drawer]');
  let request;
  let opener;
  const clocks = orderBoard.querySelectorAll('[data-wait-start]');
  function updateClocks() {
    const now = Math.floor(Date.now() / 1000);
    for (const clock of clocks) {
      const seconds = Math.max(0, now - Number(clock.dataset.waitStart));
      const minutes = Math.floor(seconds / 60);
      const hours = Math.floor(minutes / 60);
      const label = 'Đã chờ ' + (hours ? hours + 'h ' : '') + (minutes % 60) + 'p';
      if (clock.textContent !== label) clock.textContent = label;
      const style = 'wait-badge wait-' + (seconds < 900 ? 'green' : seconds <= 1800 ? 'yellow' : 'red');
      if (clock.className !== style) clock.className = style;
    }
  }
  if (clocks.length) {
    updateClocks();
    window.setInterval(updateClocks, 1000);
  }

  async function openOrder(link) {
    if (request) request.abort();
    const current = new AbortController();
    request = current;
    opener = link;
    dialog.querySelector('#drawer-title').textContent = link.textContent;
    dialog.querySelector('[data-full-order]').href = link.href;
    body.textContent = 'Đang tải chi tiết…';
    body.setAttribute('aria-busy', 'true');
    body.scrollTop = 0;
    if (!dialog.open) dialog.showModal();
    close.focus();
    try {
      const url = new URL(link.href);
      url.searchParams.set('preview', 'true');
      const response = await fetch(url, {signal: current.signal, credentials: 'same-origin'});
      if (!response.ok || response.redirected) throw new Error('Order unavailable');
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const preview = doc.querySelector('[data-order-preview]');
      if (!preview) throw new Error('Order unavailable');
      if (request !== current || !dialog.open) return;
      body.replaceChildren(preview);
      showArtworkSizes(body);
    } catch (error) {
      if (request === current && !current.signal.aborted) {
        body.textContent = 'Chưa tải được đơn. Mở trang chi tiết để thử lại.';
      }
    } finally {
      if (request === current) body.removeAttribute('aria-busy');
    }
  }

  orderBoard.addEventListener('click', event => {
    const row = event.target.closest('tr[data-order-row]');
    if (!row || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey || window.getSelection()?.toString() || !dialog.showModal) return;
    event.preventDefault();
    openOrder(row.querySelector('[data-order-link]'));
  });
  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => {
    if (event.target === dialog && event.clientX < dialog.getBoundingClientRect().left) dialog.close();
  });
  dialog.addEventListener('close', () => {
    if (request) request.abort();
    request = null;
    body.replaceChildren();
    if (opener) opener.focus({preventScroll: true});
  });
  orderBoard.addEventListener('error', event => {
    const img = event.target;
    if (img.matches?.('.order-thumb img')) {
      img.parentElement.textContent = '—';
    }
  }, true);
}
