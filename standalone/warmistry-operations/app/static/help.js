// Native popovers handle taps, outside clicks and Escape. Add hover and focus
// previews, and keep the note within the viewport even inside scrolling tables.
for (const button of document.querySelectorAll('.ui-help-button')) {
  const tip = button.popoverTargetElement;
  if (!tip) continue;
  let pinned = false;
  let closeTimer;

  function position() {
    if (!tip.matches(':popover-open')) return;
    const edge = 8;
    const rect = button.getBoundingClientRect();
    const top = rect.bottom + tip.offsetHeight + edge <= window.innerHeight
      ? rect.bottom + 3 : rect.top - tip.offsetHeight - 3;
    const left = Math.min(rect.left, document.documentElement.clientWidth - tip.offsetWidth - edge);
    tip.style.left = Math.max(edge, left) + 'px';
    tip.style.top = Math.max(edge, top) + 'px';
  }

  function preview() {
    clearTimeout(closeTimer);
    if (!tip.matches(':popover-open')) tip.showPopover();
    position();
  }

  function closePreview() {
    clearTimeout(closeTimer);
    closeTimer = setTimeout(() => {
      if (!pinned && !tip.matches(':hover') && !button.matches(':hover, :focus-visible')) tip.hidePopover();
    }, 150);
  }

  button.addEventListener('focus', preview);
  button.addEventListener('blur', closePreview);
  button.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') preview(); });
  button.addEventListener('pointerleave', closePreview);
  tip.addEventListener('pointerenter', () => clearTimeout(closeTimer));
  tip.addEventListener('pointerleave', closePreview);
  button.addEventListener('click', event => {
    event.preventDefault();
    if (pinned && tip.matches(':popover-open')) {
      tip.hidePopover();
      pinned = false;
    } else {
      preview();
      pinned = true;
    }
  });
  tip.addEventListener('toggle', () => {
    if (tip.matches(':popover-open')) {
      position();
      window.addEventListener('resize', position);
      document.addEventListener('scroll', position, true);
    } else {
      clearTimeout(closeTimer);
      pinned = false;
      window.removeEventListener('resize', position);
      document.removeEventListener('scroll', position, true);
    }
  });
}
