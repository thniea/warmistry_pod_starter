const addArea = document.querySelector('[data-add-area]');
if (addArea) {
  const areas = document.querySelector('[data-areas]');
  const template = areas.firstElementChild.cloneNode(true);
  addArea.hidden = false;
  addArea.addEventListener('click', () => {
    const row = template.cloneNode(true);
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = 'Remove print area';
    remove.className = 'btn outline small';
    remove.addEventListener('click', () => { row.remove(); addArea.disabled = false; });
    row.append(remove);
    areas.append(row);
    addArea.disabled = areas.children.length >= 4;
    row.querySelector('input').focus();
  });
}
