(() => {
  const root = document.querySelector('.catalog-browser');
  if (!root) return;
  const grid = root.querySelector('[data-catalog-page]');
  const load = root.querySelector('[data-load]');
  const search = root.querySelector('#catalog-search');
  const category = root.querySelector('#catalog-category');
  const status = root.querySelector('.catalog-status');
  const empty = root.querySelector('[data-filter-empty]');
  const products = new Map();
  const facets = new Set();
  let loading = false;
  let timer;
  let scanBudget = 10;
  let failed = false;

  function register(card) {
    const key = card.dataset.product;
    const old = products.get(key);
    if (old) {
      const variants = old.querySelector('[data-variants]');
      if (variants) {
        const choices = new Set([...variants.children].map(v => v.dataset.choice));
        for (const v of card.querySelectorAll('[data-choice]')) {
          if (!choices.has(v.dataset.choice)) variants.append(v);
        }
        old.querySelector('.catalog-no-variants').hidden = Boolean(variants.children.length);
      }
      const combined = new Set([...JSON.parse(old.dataset.facets), ...JSON.parse(card.dataset.facets)]);
      old.dataset.facets = JSON.stringify([...combined]);
      card.remove();
    } else {
      products.set(key, card);
      if (card.parentElement !== grid) grid.append(card);
    }
    for (const label of JSON.parse(card.dataset.facets)) facets.add(label);
  }

  function update() {
    const words = search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
    let count = 0;
    for (const card of products.values()) {
      const choices = [...card.querySelectorAll('[data-choice]')].map(v => v.dataset.choice + ' ' + (v.querySelector('summary,strong')?.textContent || ''));
      const text = (card.dataset.terms + ' ' + choices.join(' ')).toLowerCase();
      const match = words.every(word => text.includes(word)) &&
        (!category.value || JSON.parse(card.dataset.facets).includes(category.value));
      card.hidden = !match;
      if (match) count++;
    }
    const more = Boolean(grid.dataset.next);
    const filtering = words.length > 0 || Boolean(category.value);
    status.textContent = failed ? 'The next catalog page could not be loaded. Retry to continue.'
      : count + (count === 1 ? ' product' : ' products') + (loading ? ' · Loading more products…' : more ? ' · More products available' : '');
    empty.hidden = count > 0 || !filtering || loading || more;
    if (load) {
      load.hidden = !more;
      load.textContent = failed ? 'Retry loading products' : loading ? 'Loading products…' : 'Load more products';
      load.setAttribute('aria-disabled', String(loading));
    }
    clearTimeout(timer);
    if ((filtering || (root.dataset.sku && !products.size)) && more && !failed && !loading && scanBudget > 0 && count < 24) {
      timer = setTimeout(() => { scanBudget--; loadNext(); }, 450);
    }
  }

  function refreshFacets() {
    const selected = category.value;
    category.replaceChildren(new Option('All categories', ''));
    for (const label of [...facets].sort((a,b) => a.localeCompare(b))) category.add(new Option(label,label));
    category.value = selected;
  }

  async function loadNext() {
    if (!grid.dataset.next || loading) return;
    loading = true;
    failed = false;
    update();
    try {
      const url = new URL(grid.dataset.next, location.href);
      url.searchParams.set('part','true');
      const response = await fetch(url);
      if (!response.ok) throw new Error();
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = doc.querySelector('[data-catalog-page]');
      if (!next) throw new Error();
      for (const card of [...next.querySelectorAll('[data-product]')]) register(card);
      grid.dataset.next = next.dataset.next;
      if (load && next.dataset.next) load.href = next.dataset.next;
      if (products.size) root.querySelector('[data-initial-empty]')?.remove();
      refreshFacets();
    } catch {
      failed = true;
    } finally {
      loading = false;
      update();
    }
  }

  function missingPhoto(img) {
    if (img.matches('.catalog-photo img')) {
      img.hidden = true;
      img.nextElementSibling.hidden = false;
    }
  }
  root.addEventListener('error', event => { if (event.target instanceof HTMLImageElement) missingPhoto(event.target); }, true);
  for (const img of root.querySelectorAll('img')) if (img.complete && !img.naturalWidth) missingPhoto(img);
  for (const card of [...grid.querySelectorAll('[data-product]')]) register(card);
  refreshFacets();
  root.querySelector('.catalog-controls').hidden = false;
  function applyFilter() {
    scanBudget = 10;
    update();
  }
  search.addEventListener('input', applyFilter);
  category.addEventListener('change', applyFilter);
  if (load) load.addEventListener('click', event => { event.preventDefault(); scanBudget = 10; loadNext(); });
  update();
})();
