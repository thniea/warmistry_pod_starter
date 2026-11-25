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
      ? `Send a test order to ${provider}?`
      : `Send this order to ${provider} for production? Production charges may apply.`;
    if (!window.confirm(message)) {
      event.preventDefault();
      return;
    }

    button.disabled = true;
    button.textContent = 'Sending to provider…';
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
        : 'Dimensions unavailable';
      const summary = card.querySelector('[data-print-match]');
      if (summary) {
        const width = Number(summary.dataset.width), height = Number(summary.dataset.height);
        const known = width > 0 && height > 0;
        const matches = loaded && known && image.naturalWidth === width && image.naturalHeight === height;
        const dpi = Number(summary.dataset.dpi);
        const size = loaded ? image.naturalWidth + '×' + image.naturalHeight + ' px' : '';
        const comparison = !loaded ? 'File dimensions unavailable' : !known ? 'Print area dimensions unavailable'
          : matches ? 'File matches print area' : 'File dimensions differ from print area';
        summary.textContent = (matches ? '✓ ' : '') + [size, dpi > 0 ? dpi + ' DPI in template' : '', comparison].filter(Boolean).join(' · ');
        summary.classList.toggle('matches', matches);
        summary.classList.toggle('mismatch', loaded && known && !matches);
      }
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
      message.textContent = 'The file exceeds 12 MB.';
      input.setCustomValidity(message.textContent);
      return;
    }
    message.textContent = 'Reading new file…';
    objectUrl = URL.createObjectURL(file);
    image.src = objectUrl;
  });
  image.addEventListener('load', () => {
    message.textContent = 'Selected file · ' + image.naturalWidth + ' × ' + image.naturalHeight + ' px';
  });
  image.addEventListener('error', () => {
    message.textContent = 'Could not read the image. Choose a PNG or JPG file.';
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
      result.textContent = 'Tracking number copied';
    } catch {
      const range = document.createRange();
      range.selectNodeContents(number);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      result.textContent = 'Press Ctrl+C or ⌘C to copy the selected tracking number.';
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
  const statusSlot = dialog.querySelector('[data-drawer-status]');
  const metaSlot = dialog.querySelector('[data-drawer-meta]');
  const copyStatus = dialog.querySelector('[data-copy-status]');
  const listClocks = orderBoard.querySelectorAll('[data-wait-start]');
  function updateClocks() {
    const now = Math.floor(Date.now() / 1000);
    const headerClock = metaSlot.querySelector('[data-wait-start]');
    const clocks = headerClock ? [...listClocks, headerClock] : listClocks;
    for (const clock of clocks) {
      const seconds = Math.max(0, now - Number(clock.dataset.waitStart));
      const minutes = Math.floor(seconds / 60);
      const hours = Math.floor(minutes / 60);
      const label = 'Waited ' + (hours ? hours + 'h ' : '') + (minutes % 60) + 'm';
      if (clock.textContent !== label) clock.textContent = label;
      const style = 'wait-badge wait-' + (seconds < 900 ? 'green' : seconds <= 1800 ? 'yellow' : 'red');
      if (clock !== headerClock && clock.className !== style) clock.className = style;
    }
  }
  updateClocks();
  window.setInterval(updateClocks, 1000);

  async function openOrder(link) {
    if (request) request.abort();
    const current = new AbortController();
    request = current;
    opener = link;
    statusSlot.replaceChildren();
    metaSlot.replaceChildren();
    copyStatus.textContent = '';
    dialog.querySelector('#drawer-title').textContent = link.textContent;
    dialog.querySelector('[data-full-order]').href = link.href;
    body.textContent = 'Loading order details…';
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
      statusSlot.replaceChildren(preview.querySelector('[data-status-fragment]').content);
      metaSlot.replaceChildren(preview.querySelector('[data-meta-fragment]').content);
      body.replaceChildren(preview);
      updateClocks();
      showArtworkSizes(body);
    } catch (error) {
      if (request === current && !current.signal.aborted) {
        body.textContent = 'Could not load this order. Open the order details page to try again.';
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
    openOrder(row.closest('tbody').querySelector('[data-order-link]'));
  });
  close.addEventListener('click', () => dialog.close());
  const grip = dialog.querySelector('.drawer-grip');
  function resizeDrawer(width) {
    const maximum = Math.min(900, window.innerWidth);
    const actual = Math.max(Math.min(520, maximum), Math.min(maximum, Math.round(width)));
    dialog.style.setProperty('--drawer-width', actual + 'px');
    grip.setAttribute('aria-valuenow', actual);
    grip.setAttribute('aria-valuemax', maximum);
  }
  grip.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    grip.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  grip.addEventListener('pointermove', event => {
    if (grip.hasPointerCapture(event.pointerId)) resizeDrawer(window.innerWidth - event.clientX);
  });
  grip.addEventListener('keydown', event => {
    const width = dialog.getBoundingClientRect().width;
    const widths = {ArrowLeft: width + 40, ArrowRight: width - 40, Home: 520, End: 900};
    if (!(event.key in widths)) return;
    event.preventDefault();
    resizeDrawer(widths[event.key]);
  });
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

const customerTable = document.querySelector('.customer-table');
customerTable?.addEventListener('click', event => {
  const row = event.target.closest('[data-customer-row]');
  if (!row || event.target.closest('a,button') || event.button !== 0 || event.ctrlKey || event.metaKey ||
      event.altKey || event.shiftKey || window.getSelection()?.toString()) return;
  row.querySelector('[data-customer-link]').click();
});
const entryForm = document.querySelector('.crm-entry');
if (entryForm) {
  const kind = entryForm.elements.kind;
  const resolution = entryForm.querySelector('[data-resolution]');
  function updateEntryFields() {
    entryForm.elements.order_id.required = kind.value === 'complaint';
    if (resolution) {
      resolution.hidden = kind.value !== 'resolved';
      entryForm.elements.resolves_id.disabled = resolution.hidden;
      entryForm.elements.resolves_id.required = !resolution.hidden;
    }
    entryForm.elements.order_id.disabled = kind.value === 'resolved';
  }
  kind.addEventListener('change', updateEntryFields);
  updateEntryFields();
}

const lightbox = document.querySelector('.artwork-lightbox');
if (lightbox) {
  const image = lightbox.querySelector('img');
  const viewport = lightbox.querySelector('.lightbox-viewport');
  const errorMessage = viewport.querySelector('p');
  const scaleButtons = lightbox.querySelectorAll('[data-scale]');
  function setScale(value) {
    lightbox.dataset.zoom = value;
    if (image.naturalWidth) image.style.setProperty('--double-width', (2 * image.naturalWidth) + 'px');
    for (const button of scaleButtons) button.setAttribute('aria-pressed', String(button.dataset.scale === value));
    viewport.scrollTo(0, 0);
  }
  lightbox.querySelector('[data-close-lightbox]').addEventListener('click', () => lightbox.close());
  for (const button of scaleButtons) button.addEventListener('click', () => setScale(button.dataset.scale));
  image.addEventListener('load', () => {
    image.style.setProperty('--double-width', (2 * image.naturalWidth) + 'px');
  });
  image.addEventListener('error', () => {
    if (!lightbox.open) return;
    image.hidden = true;
    errorMessage.hidden = false;
  });
  image.addEventListener('click', () => setScale(lightbox.dataset.zoom === 'fit' ? '100' : 'fit'));
  lightbox.addEventListener('close', () => image.removeAttribute('src'));
  lightbox.addEventListener('click', event => {
    if (event.target !== lightbox) return;
    const rect = lightbox.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) lightbox.close();
  });
  document.addEventListener('click', async event => {
    const art = event.target.closest('[data-zoom-artwork]');
    if (art && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      lightbox.querySelector('#lightbox-title').textContent = art.dataset.zoomArtwork;
      lightbox.querySelector('[data-lightbox-original]').href = art.href;
      image.hidden = false;
      errorMessage.hidden = true;
      image.alt = art.dataset.zoomArtwork;
      image.src = art.href;
      setScale('fit');
      lightbox.showModal();
      return;
    }
    const button = event.target.closest('[data-copy-field]');
    if (!button) return;
    const value = button.parentElement.querySelector('[data-field-value]');
    const copyStatus = button.closest('.order-drawer, [data-order-page]')?.querySelector('[data-copy-status]');
    if (!value || !copyStatus) return;
    try {
      await navigator.clipboard.writeText(value.textContent);
      if (value.isConnected) copyStatus.textContent = button.getAttribute('aria-label').replace(/^Copy\b/i, 'Copied');
    } catch {
      if (!value.isConnected) return;
      const range = document.createRange();
      range.selectNodeContents(value);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      copyStatus.textContent = 'Text selected. Press Ctrl+C or ⌘C to copy.';
    }
  });

}

const orderWork = document.querySelector('[data-order-page]');
if (orderWork) {
  const header = orderWork.querySelector('.work-header');
  function placeActions() {
    orderWork.style.setProperty('--order-header-height', Math.ceil(header.getBoundingClientRect().height) + 'px');
  }
  new ResizeObserver(placeActions).observe(header);
  placeActions();
  orderWork.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    const target = document.getElementById(link.hash.slice(1));
    if (target?.matches('details')) target.open = true;
  });
  const clock = header.querySelector('[data-page-clock]');
  if (clock) {
    const refresh = () => {
      const minutes = Math.max(0, Math.floor((Date.now()/1000 - Number(clock.dataset.pageClock))/60));
      const hours = Math.floor(minutes/60);
      clock.textContent = 'Waited ' + (hours ? hours + 'h ' : '') + minutes%60 + 'm';
    };
    refresh();
    window.setInterval(refresh, 15000);
  }
}

document.addEventListener('click', async (event) => {
  const button = event.target.closest('[data-chat-copy]');
  if (!button) return;
  const panel = button.closest('.chat-handoff');
  const prompt = panel.querySelector('[data-chat-prompt]');
  const status = panel.querySelector('[data-chat-status]');
  try {
    await navigator.clipboard.writeText(prompt.value);
    status.textContent = 'Prompt copied. Open ChatGPT, paste the prompt and attach the selected images.';
  } catch {
    prompt.closest('details').open = true;
    prompt.focus();
    prompt.select();
    status.textContent = 'Prompt selected. Press Ctrl+C or ⌘C to copy.';
  }
});


document.addEventListener('click', async event => {
  const button = event.target.closest('[data-chat-copy-image]');
  if (!button) return;
  const panel = button.closest('.chat-handoff');
  const layout = panel.querySelector('[data-chat-layout]');
  const status = panel.querySelector('[data-chat-status]');
  button.disabled = true;
  try {
    if (!window.ClipboardItem || !navigator.clipboard?.write) throw Error();
    const image = fetch(layout.href, {credentials:'same-origin', redirect:'error', cache:'no-store'})
      .then(async response => {
        if (!response.ok) throw Error();
        const blob = await response.blob();
        if (blob.type !== 'image/png' || !blob.size) throw Error();
        return blob;
      });
    await navigator.clipboard.write([new ClipboardItem({'image/png':image})]);
    status.textContent = 'Template image copied. Click the ChatGPT message box and press Ctrl+V or ⌘V. Wait for the image to appear before sending.';
  } catch {
    layout.closest('details').open = true;
    layout.focus();
    status.textContent = 'Could not copy the image. Download the Teeinblue template and drag the PNG into the ChatGPT message box.';
  } finally {
    button.disabled = false;
  }
});
