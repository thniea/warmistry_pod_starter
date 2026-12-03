(() => {
  const root = document.querySelector('.connections');
  if (!root) return;

  const policy = root.querySelector('.cx-policy');
  const confirmLive = policy?.elements.confirm_live;
  function updateConfirmation() {
    if (!confirmLive) return;
    confirmLive.required = policy.elements.mode.value === 'live';
    if (!confirmLive.required) confirmLive.checked = false;
  }
  policy?.addEventListener('change', updateConfirmation);
  updateConfirmation();

  for (const form of root.querySelectorAll('form[data-busy]')) {
    form.addEventListener('submit', event => {
      if (form.getAttribute('aria-busy') === 'true') {
        event.preventDefault();
        return;
      }
      const button = form.querySelector('button[type="submit"]');
      form.setAttribute('aria-busy', 'true');
      button.dataset.original = button.textContent;
      button.textContent = form.dataset.busy;
      button.disabled = true;
    });
  }
  window.addEventListener('pageshow', () => {
    for (const button of root.querySelectorAll('button[data-original]')) {
      button.disabled = false;
      button.textContent = button.dataset.original;
      delete button.dataset.original;
      button.form.removeAttribute('aria-busy');
    }
    updateConfirmation();
  });
})();
