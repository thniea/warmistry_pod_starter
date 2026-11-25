(() => {
  if (!/^\/orders\/\d+$/.test(location.pathname)) return;
  const drafts = new Map();
  const limit = 12 * 1024 * 1024;
  const allowed = {'image/png':'png','image/jpeg':'jpg','image/webp':'webp'};
  function enable(launch) {
    launch.dataset.sourceRefresh = 'supported';
    launch.dataset.attachmentCheck = 'supported';
    launch.hidden = false;
  }

  for (const launch of document.querySelectorAll('[data-chat-launch]')) enable(launch);

  async function refreshSources(panel) {
    const csrf = panel.dataset.chatRefresh;
    const prompt = panel.querySelector('[data-chat-prompt]');
    if (!csrf || prompt.value !== prompt.defaultValue ||
        [...panel.querySelectorAll('input[type=file]')].some(f => f.files.length) ||
        [...panel.querySelectorAll('[data-chat-photo]')].some(f => f.checked !== f.defaultChecked)) return panel;
    const refreshed = await fetch(location.pathname + '/ai-sources?draft=1', {
      method:'POST', credentials:'same-origin', mode:'same-origin', redirect:'error', cache:'no-store',
      body:new URLSearchParams({csrf})
    });
    if (!refreshed.ok) {
      throw Error('Could not load personalization from Teeinblue. Check the source or add an original photo for this print area.');
    }
    const response = await fetch(location.pathname,{credentials:'same-origin',redirect:'error',cache:'no-store'});
    if (!response.ok) {
      throw Error('Could not load Teeinblue data. Reload the order.');
    }
    const doc = new DOMParser().parseFromString(await response.text(),'text/html');
    const fresh = [...doc.querySelectorAll('.chat-handoff')].find(p =>
      p.dataset.chatItem === panel.dataset.chatItem && p.dataset.chatArea === panel.dataset.chatArea);
    if (!fresh?.querySelector('[data-chat-launch]')) {
      throw Error('The status of this print area has changed. Reload the order to review it.');
    }
    // Move only controls from the authenticated application, never supplier HTML.
    fresh.removeAttribute('data-chat-refresh');
    enable(fresh.querySelector('[data-chat-launch]'));
    panel.replaceWith(fresh);
    return fresh;
  }

  async function fromOrder(path) {
    const url = new URL(path, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith(location.pathname + '/items/') ||
        !/^\/orders\/\d+\/items\/\d+\/chat-reference\/[a-z0-9_-]+\/(layout|[a-f0-9]{64})$/.test(url.pathname)) {
      throw Error('This image link does not belong to a print area on this order.');
    }
    const res = await fetch(url.href, {credentials:'same-origin', redirect:'error', cache:'no-store'});
    if (!res.ok) throw Error('Could not load the selected image. Reload the order and check the original photo.');
    return res.blob();
  }

  function asDataUrl(blob) {
    return new Promise((resolve,reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }

  chrome.runtime.onMessage.addListener((msg, sender, reply) => {
    if (sender.id !== chrome.runtime.id || sender.tab) return;
    const draft = drafts.get(msg.token);
    if (!draft) { reply(null); return; }
    if (msg.type === 'claim') {
      reply({prompt:draft.prompt, files:draft.files.map(f => f.name)});
    } else if (msg.type === 'file') {
      const file = draft.files[msg.index];
      if (!file || !Number.isInteger(msg.index)) { reply(null); return; }
      asDataUrl(file).then(data => reply({data}), () => reply(null));
      return true;
    } else if (msg.type === 'done' || msg.type === 'failed') {
      draft.status.textContent = msg.type === 'done' ? 'Draft ready. All attachments are visible in ChatGPT. Review the images, then click Send.'
        : 'Draft incomplete. Check the attachments in ChatGPT. If the template is missing, copy the template image and paste it into the message box.';
      drafts.delete(msg.token);
      reply({ok:true});
    }
  });

  document.addEventListener('click', async event => {
    let launch = event.target.closest('[data-chat-launch]');
    if (!launch || !event.isTrusted || launch.disabled) return;
    let panel = launch.closest('.chat-handoff');
    let status = panel.querySelector('[data-chat-status]');
    launch.disabled = true;
    let token;
    try {
      if (panel.dataset.chatRefresh) {
        status.textContent = 'Loading original photos and personalization for this print area from Teeinblue…';
        panel = await refreshSources(panel);
        launch = panel.querySelector('[data-chat-launch]');
        launch.disabled = true;
        status = panel.querySelector('[data-chat-status]');
      }
      if (panel.hasAttribute('data-chat-needs-window')) {
        const form = panel.querySelector('[data-chat-window-form]');
        if (form) form.open = true;
        throw Error('This print area needs a photo mask. Save a mask with the correct dimensions before extending the background.');
      }
      const prompt = panel.querySelector('[data-chat-prompt]').value.trim();
      if (!prompt || prompt.length > 14000) throw Error('Check the prompt before opening ChatGPT.');
      const selected = [...panel.querySelectorAll('[data-chat-photo]:checked')];
      const local = [...panel.querySelector('[data-chat-local]').files];
      if (selected.length + local.length > 4) {
        panel.querySelector('details').open = true;
        throw Error('Select up to four original customer photos per print area.');
      }
      const files = [];
      function add(blob, name) {
        if (!blob.size || blob.size > limit || !Object.hasOwn(allowed,blob.type)) {
          throw Error('Choose a PNG, JPG or WebP image, up to 12 MB per file.');
        }
        files.push(new File([blob], name + '.' + allowed[blob.type], {type:blob.type}));
      }
      status.textContent = 'Preparing images and prompt…';
      for (const field of selected) add(await fromOrder(field.value),'customer-' + (files.length+1));
      for (const file of local) add(file,'customer-' + (files.length+1));
      add(await fromOrder(panel.querySelector('[data-chat-layout]').href), 'teeinblue');
      const mask = panel.querySelector('[data-chat-mask]').files[0];
      if (mask) add(mask,'print-mask');
      token = crypto.randomUUID();
      drafts.set(token, {prompt, files, status});
      setTimeout(() => drafts.delete(token), 300000);
      const result = await chrome.runtime.sendMessage({type:'open',token});
      if (!result?.ok) throw Error('Could not open the draft. Use the copy buttons on this order, then open ChatGPT.');
      status.textContent = 'ChatGPT is open. Keep this order open while the images transfer.';
    } catch (error) {
      if (token) drafts.delete(token);
      status.textContent = error.message || 'Could not prepare the draft.';
    } finally {
      launch.disabled = false;
    }
  });
})();
