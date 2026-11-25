(() => {
  const request = (type, index) => chrome.runtime.sendMessage({type, index});
  const onHome = () => location.origin === 'https://chatgpt.com' && location.pathname === '/';
  const findEditor = () => document.querySelector('#prompt-textarea[contenteditable=true],textarea#prompt-textarea');
  const editorText = el => el.tagName === 'TEXTAREA' ? el.value : el.textContent;
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

  async function waitForEditor() {
    for (let n=0; n<120 && onHome(); n++) {
      const el = findEditor();
      if (el && el.getClientRects().length) return el;
      await delay(250);
    }
    throw Error();
  }

  function insert(el, text) {
    el.focus();
    if (el.tagName === 'TEXTAREA') {
      const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;
      set.call(el, text);
      el.dispatchEvent(new Event('input', {bubbles:true}));
    } else {
      const range = document.createRange();
      range.selectNodeContents(el);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      if (!document.execCommand('insertText',false,text)) throw Error();
    }
    const value = el.tagName === 'TEXTAREA' ? el.value : el.innerText;
    if (value.replace(/\s+/g,' ').trim() !== text.replace(/\s+/g,' ').trim()) throw Error();
  }

  function attachmentInput(el) {
    const inputs = [...document.querySelectorAll('input[type=file]')].filter(i =>
      !i.disabled && !i.hasAttribute('capture') && (!i.accept || /image|\.png|\*\/\*/i.test(i.accept)));
    const preferred = inputs.find(i => ['upload-files','upload-file-input'].includes(i.id) ||
      i.dataset.testid === 'upload-file-input');
    if (preferred) return preferred;
    const scoped = inputs.filter(i => el.closest('form')?.contains(i));
    const matches = scoped.length ? scoped : inputs;
    return matches.length === 1 ? matches[0] : null;
  }

  async function prepare() {
    if (!onHome()) return;
    const draft = await request('claim');
    if (!draft || typeof draft.prompt !== 'string' || !Array.isArray(draft.files)) return;
    try {
      await waitForEditor();
      const transfer = new DataTransfer();
      for (const [i,name] of draft.files.entries()) {
        const part = await request('file', i);
        if (!part?.data) throw Error();
        const match = /^data:(image\/(?:png|jpeg|webp));base64,/.exec(part.data);
        if (!match) throw Error();
        const raw = atob(part.data.slice(match[0].length));
        const bytes = Uint8Array.from(raw, char => char.charCodeAt(0));
        transfer.items.add(new File([bytes],name,{type:match[1]}));
      }
      const editor = findEditor();
      if (!onHome() || !editor || editorText(editor).trim() ||
          document.querySelector('[data-testid="attachment-preview"]')) throw Error();
      const input = attachmentInput(editor);
      if (!input || input.files.length || (transfer.files.length > 1 && !input.multiple)) throw Error();
      insert(editor, draft.prompt);
      input.files = transfer.files;
      input.dispatchEvent(new Event('change',{bubbles:true}));
      await request('done');
    } catch {
      await request('failed');
      if (onHome()) {
        const hint = document.createElement('p');
        hint.setAttribute('role','status');
        hint.textContent = 'Warmistry chưa điền đủ nội dung và ảnh. Quay lại trang đơn để sao chép yêu cầu và tải ảnh cho mặt in này.';
        const editor = findEditor();
        if (editor) (editor.closest('form') || editor).before(hint);
      }
    }
  }
  prepare().catch(() => {});
})();
