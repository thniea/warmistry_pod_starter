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
