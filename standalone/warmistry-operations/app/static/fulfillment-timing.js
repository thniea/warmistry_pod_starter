for (const form of document.querySelectorAll('[data-fulfillment-timing]')) {
  const kind = form.elements.kind;
  function showFields() {
    const due = kind.value.endsWith('_due');
    const fields = {
      provider: kind.value !== 'delivery_due',
      parcel: ['handoff', 'delivered'].includes(kind.value),
      day: due,
      zone: due,
      happened: !due && kind.value !== 'service',
      service: kind.value === 'service'
    };
    for (const [name, visible] of Object.entries(fields)) {
      const input = form.elements[name];
      input.closest('label').hidden = !visible;
      input.disabled = !visible;
      input.required = visible;
    }
    for (const option of form.elements.parcel.options) {
      if (option.dataset.provider) option.disabled = option.dataset.provider !== form.elements.provider.value;
    }
    if (form.elements.parcel.selectedOptions[0]?.disabled) form.elements.parcel.value = '';
  }
  kind.addEventListener('change', showFields);
  form.elements.provider.addEventListener('change', showFields);
  showFields();
}
