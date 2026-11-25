(() => {
  if (!/^\/orders\/\d+$/.test(location.pathname)) return;
  const drafts = new Map();
  const limit = 12 * 1024 * 1024;
  const allowed = {'image/png':'png','image/jpeg':'jpg','image/webp':'webp'};
  for (const launch of document.querySelectorAll('[data-chat-launch]')) {
    launch.dataset.attachmentCheck = 'supported';
    launch.hidden = false;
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
    const launch = event.target.closest('[data-chat-launch]');
    if (!launch || !event.isTrusted || launch.disabled) return;
    const panel = launch.closest('.chat-handoff');
    const status = panel.querySelector('[data-chat-status]');
    launch.disabled = true;
    let token;
    try {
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
