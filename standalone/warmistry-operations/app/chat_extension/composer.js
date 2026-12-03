(() => {
  const request = (type, index) => chrome.runtime.sendMessage({type, index});
  const onHome = () => location.origin === 'https://chatgpt.com' && location.pathname === '/';
  const visible = el => el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true}) && el.getClientRects().length > 0;
  const findEditor = () => [...document.querySelectorAll(
    '#prompt-textarea[contenteditable=true],textarea#prompt-textarea,textarea#mobile-composer-prompt'
  )].find(visible);
  const composer = editor => editor.closest('form,[data-type="unified-composer"],[data-testid="composer"]');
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

  function attachmentInput(root) {
    const candidates = [...document.querySelectorAll('input[type=file]')].filter(input =>
      !input.disabled && !input.hasAttribute('capture') && !/camera/i.test(input.id) &&
      (!input.accept || /image|\.png|\*\/\*/i.test(input.accept)) &&
      (root.contains(input) || ['upload-files','upload-file-input'].includes(input.id)));
    return candidates.find(input => input.id.endsWith('-photos-input')) ||
      candidates.find(input => ['upload-files','upload-file-input'].includes(input.id) ||
        input.dataset.testid === 'upload-file-input') ||
      (candidates.length === 1 ? candidates[0] : null);
  }

  function attachmentState(root, names) {
    const thumbnails = [...root.querySelectorAll('img')].filter(img => visible(img) &&
      (names.includes(img.alt) || img.closest('[aria-label="Attached images"],[data-testid*="attachment"]') ||
        img.src.startsWith('blob:') || /uploaded image|ảnh đã tải/i.test(img.alt)));
    const controls = [...root.querySelectorAll('button[aria-label],[data-testid*="attachment"],[data-testid*="remove-file"]')]
      .filter(el => visible(el) && (/remove|delete|gỡ|xóa|xoá/i.test(el.getAttribute('aria-label') || '') ||
        /attachment-preview|remove-file/i.test(el.dataset.testid || '')));
    const named = names.every(name => thumbnails.some(img => img.alt === name && img.complete && img.naturalWidth > 0) ||
      controls.some(el => [el.getAttribute('aria-label'), el.title, el.innerText]
        .some(label => label && (label === name || label.endsWith(': ' + name)))));
    const loading = [...root.querySelectorAll('[aria-busy=true],[role=progressbar],progress,[data-testid*="upload-error"],[role=alert]')]
      .some(visible);
    const completeImages = thumbnails.length === names.length &&
      thumbnails.every(img => img.complete && img.naturalWidth > 0 && (!/\.(png|webp|jpe?g)$/i.test(img.alt) || names.includes(img.alt)));
    return {any:!!(thumbnails.length || controls.length), ready:names.length > 0 && !loading && thumbnails.every(img => img.complete && img.naturalWidth > 0) && (named || completeImages)};
  }

  async function attach(editor, transfer, names) {
    const root = composer(editor);
    if (!root || attachmentState(root, names).any) throw Error();
    const input = attachmentInput(root);
    if (input && !input.files.length && (names.length === 1 || input.multiple)) {
      input.files = transfer.files;
      for (const type of ['input','change']) input.dispatchEvent(new Event(type, {bubbles:true,composed:true}));
    } else if (!input || !input.files.length) {
      editor.focus();
      editor.dispatchEvent(new ClipboardEvent('paste', {clipboardData:transfer,bubbles:true,cancelable:true,composed:true}));
    } else throw Error();
    // The file input can be cleared immediately. Wait for the chat's own rendered attachments.
    let consecutive = 0;
    const deadline = Date.now() + 19000;
    while (Date.now() < deadline && onHome()) {
      const current = findEditor();
      if (current && editorText(current).trim()) throw Error();
      const currentRoot = current && composer(current);
      consecutive = currentRoot && attachmentState(currentRoot, names).ready ? consecutive + 1 : 0;
      if (consecutive >= 3) return current;
      await delay(250);
    }
    throw Error();
  }

  function showRecovery(files) {
    const editor = findEditor();
    if (!editor) return;
    const box = document.createElement('div');
    box.setAttribute('role','status');
    box.textContent = 'Warmistry could not confirm all attachments. Check which images are visible, then use the + button to add any missing files. ';
    for (const file of files) {
      const link = document.createElement('a');
      link.href = URL.createObjectURL(file);
      link.download = file.name;
      link.textContent = 'Download ' + file.name;
      box.append(link, ' ');
    }
    box.append('When all images are visible, copy the prompt from the order page and paste it into ChatGPT.');
    (composer(editor) || editor).before(box);
  }

  async function prepare() {
    if (!onHome()) return;
    const draft = await request('claim');
    if (!draft || typeof draft.prompt !== 'string' || !Array.isArray(draft.files)) return;
    const files = [];
    try {
      await waitForEditor();
      for (const [i,name] of draft.files.entries()) {
        const part = await request('file', i);
        if (!part?.data) throw Error();
        const match = /^data:(image\/(?:png|jpeg|webp));base64,/.exec(part.data);
        if (!match) throw Error();
        const raw = atob(part.data.slice(match[0].length));
        const bytes = Uint8Array.from(raw, char => char.charCodeAt(0));
        files.push(new File([bytes],name,{type:match[1]}));
      }
      const editor = findEditor();
      if (!onHome() || !editor || editorText(editor).trim() || !draft.files.length) throw Error();
      const transfer = new DataTransfer();
      for (const file of files) transfer.items.add(file);
      const readyEditor = await attach(editor, transfer, draft.files);
      insert(readyEditor, draft.prompt);
      await delay(250);
      const current = findEditor();
      if (!onHome() || !current || !composer(current) || !attachmentState(composer(current), draft.files).ready) throw Error();
      await request('done');
    } catch {
      if (onHome()) showRecovery(files);
      await request('failed');
    }
  }
  prepare().catch(() => {});
})();
