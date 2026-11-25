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
      throw Error('Chưa đọc được cá nhân hóa từ Teeinblue. Kiểm tra lại nguồn hoặc bổ sung ảnh gốc cho mặt này.');
    }
    const response = await fetch(location.pathname,{credentials:'same-origin',redirect:'error',cache:'no-store'});
    if (!response.ok) {
      throw Error('Chưa đọc được dữ liệu Teeinblue. Hãy tải lại đơn.');
    }
    const doc = new DOMParser().parseFromString(await response.text(),'text/html');
    const fresh = [...doc.querySelectorAll('.chat-handoff')].find(p =>
      p.dataset.chatItem === panel.dataset.chatItem && p.dataset.chatArea === panel.dataset.chatArea);
    if (!fresh?.querySelector('[data-chat-launch]')) {
      throw Error('Trạng thái mặt in đã thay đổi. Hãy tải lại đơn để kiểm tra.');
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
      throw Error('Đường dẫn ảnh không thuộc mặt in của đơn.');
    }
    const res = await fetch(url.href, {credentials:'same-origin', redirect:'error', cache:'no-store'});
    if (!res.ok) throw Error('Chưa tải được ảnh đã chọn. Hãy tải lại đơn và kiểm tra ảnh gốc.');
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
      draft.status.textContent = msg.type === 'done' ? 'Đã điền bản nháp. ChatGPT đã hiển thị đủ ảnh đính kèm. Kiểm tra ảnh rồi bấm Gửi.'
        : 'Chưa điền đủ bản nháp. Kiểm tra ảnh trong ChatGPT. Với mẫu còn thiếu, bấm Sao chép ảnh mẫu rồi dán vào khung chat.';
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
        status.textContent = 'Đang đọc ảnh gốc và tùy chỉnh của mặt in từ Teeinblue…';
        panel = await refreshSources(panel);
        launch = panel.querySelector('[data-chat-launch]');
        launch.disabled = true;
        status = panel.querySelector('[data-chat-status]');
      }
      if (panel.hasAttribute('data-chat-needs-window') && !panel.querySelector('[data-chat-mask]').files.length) {
        const form = panel.querySelector('[data-chat-window-form]');
        if (form) form.open = true;
        throw Error('Mặt này cần khuôn vùng ảnh. Hãy lưu khuôn đúng kích thước trước khi mở rộng nền.');
      }
      const prompt = panel.querySelector('[data-chat-prompt]').value.trim();
      if (!prompt || prompt.length > 14000) throw Error('Kiểm tra nội dung yêu cầu trước khi mở ChatGPT.');
      const selected = [...panel.querySelectorAll('[data-chat-photo]:checked')];
      const local = [...panel.querySelector('[data-chat-local]').files];
      if (selected.length + local.length > 4) {
        panel.querySelector('details').open = true;
        throw Error('Chỉ chọn tối đa bốn ảnh gốc của khách cho mỗi mặt in.');
      }
      const files = [];
      function add(blob, name) {
        if (!blob.size || blob.size > limit || !Object.hasOwn(allowed,blob.type)) {
          throw Error('Mỗi ảnh phải là PNG, JPG hoặc WebP tối đa 12 MB.');
        }
        files.push(new File([blob], name + '.' + allowed[blob.type], {type:blob.type}));
      }
      status.textContent = 'Đang chuẩn bị ảnh và yêu cầu…';
      for (const field of selected) add(await fromOrder(field.value),'customer-' + (files.length+1));
      for (const file of local) add(file,'customer-' + (files.length+1));
      add(await fromOrder(panel.querySelector('[data-chat-layout]').href), 'teeinblue');
      const mask = panel.querySelector('[data-chat-mask]').files[0];
      if (mask) add(mask,'print-mask');
      token = crypto.randomUUID();
      drafts.set(token, {prompt, files, status});
      setTimeout(() => drafts.delete(token), 300000);
      const result = await chrome.runtime.sendMessage({type:'open',token});
      if (!result?.ok) throw Error('Chưa mở được bản nháp. Dùng các nút sao chép và mở ChatGPT.');
      status.textContent = 'Đã mở tab ChatGPT. Giữ trang đơn này mở trong lúc chuyển ảnh.';
    } catch (error) {
      if (token) drafts.delete(token);
      status.textContent = error.message || 'Chưa chuẩn bị được bản nháp.';
    } finally {
      launch.disabled = false;
    }
  });
})();
