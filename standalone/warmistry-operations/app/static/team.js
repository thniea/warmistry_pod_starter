const rolePicker = document.querySelector('[data-role-picker]');
if (rolePicker) {
  const hints = document.querySelectorAll('[data-role-hint]');
  const update = () => {
    for (const hint of hints) hint.hidden = hint.dataset.roleHint !== rolePicker.value;
  };
  rolePicker.addEventListener('change', update);
  update();
}

document.querySelectorAll('[data-team-row]').forEach(row => {
  row.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.altKey || event.shiftKey || event.target.closest('a,button,details,input,select') ||
        window.getSelection()?.toString()) return;
    const link = row.querySelector('[data-team-profile]');
    if (link) window.location.assign(link.href);
  });
});
