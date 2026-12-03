(() => {
  const panel = document.querySelector('[data-action-checks]');
  if (!panel) return;
  const retry = document.querySelector('[data-refresh-checks]');
  async function refresh() {
    retry.disabled = true;
    panel.textContent = 'Checking files, mapping and previous submissions…';
    try {
      const response = await fetch(panel.dataset.actionChecks, {cache: 'no-store', redirect: 'error'});
      if (!response.ok) throw new Error();
      const template = document.createElement('template');
      template.innerHTML = await response.text();
      if (!template.content.querySelector('[data-automatic-checks]')) throw new Error();
      const milestone = template.content.querySelector('[data-current-milestone]');
      if (milestone) {
        document.querySelector('[data-order-milestone]')?.replaceChildren(milestone.content);
        milestone.remove();
      }
      panel.replaceChildren(template.content);
      const form = panel.querySelector('form');
      if (!form) return;
      const button = form.querySelector('button');
      const update = () => {
        button.disabled = button.dataset.blocked === 'yes' || !form.elements.confirm.checked ||
          (form.elements.reason && !form.elements.reason.value.trim());
      };
      form.addEventListener('input', update);
      form.addEventListener('submit', event => {
        if (button.disabled) { event.preventDefault(); return; }
        button.disabled = true;
        retry.disabled = true;
        button.textContent = 'Processing…';
      });
      update();
    } catch {
      panel.textContent = 'Checks unavailable or the order changed. Reload the order to continue.';
      const link = document.createElement('a');
      link.href = location.pathname;
      link.textContent = 'Reload order';
      panel.append(' ', link);
    } finally {
      retry.disabled = false;
    }
  }
  panel.addEventListener('click', event => {
    const link = event.target.closest('a[href^="#"]');
    const target = link && document.getElementById(link.hash.slice(1));
    if (target && target.tagName === 'DETAILS') target.open = true;
  });
  retry.addEventListener('click', refresh);
  window.addEventListener('pageshow', event => { if (event.persisted) refresh(); });
  refresh();
})();
