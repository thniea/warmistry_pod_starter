// Session storage contains routing metadata only. Artwork stays in the source tab.
const OPS = 'https://warmistry-ops-v3wj.onrender.com';
const CHAT = 'https://chatgpt.com/';
const routeKey = id => 'draft-' + id;

async function route(message, sender) {
  if (!sender.tab || sender.frameId !== 0 || sender.id !== chrome.runtime.id) return;
  const url = new URL(sender.url);
  if (message.type === 'open') {
    if (url.origin !== OPS || !/^\/orders\/\d+$/.test(url.pathname) ||
        !/^[\da-f-]{36}$/.test(message.token)) return;
    const tab = await chrome.tabs.create({url:'about:blank', active:false});
    const key = routeKey(tab.id);
    try {
      await chrome.storage.session.set({[key]:{source:sender.tab.id, document:sender.documentId,
        token:message.token, expires:Date.now() + 300000}});
      await chrome.tabs.update(tab.id, {url:CHAT, active:true});
    } catch (error) {
      await chrome.storage.session.remove(key);
      await chrome.tabs.remove(tab.id).catch(() => {});
      throw error;
    }
    return {ok:true};
  }
  if (url.origin !== 'https://chatgpt.com' || url.pathname !== '/') return;
  const key = routeKey(sender.tab.id);
  const link = (await chrome.storage.session.get(key))[key];
  if (!link || link.expires <= Date.now()) {
    if (link) await chrome.storage.session.remove(key);
    return;
  }
  if (message.type === 'claim') {
    if (link.target) return;
    await chrome.storage.session.set({[key]:{...link, target:sender.documentId}});
  } else if (!link.target || link.target !== sender.documentId) return;
  if (!['claim','file','done','failed'].includes(message.type)) return;
  try {
    return await chrome.tabs.sendMessage(link.source, {
      type:message.type, index:message.index, token:link.token
    }, {documentId:link.document, frameId:0});
  } finally {
    if (message.type === 'done' || message.type === 'failed') await chrome.storage.session.remove(key);
  }
}
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  route(msg, sender).then(result => reply(result || null), () => reply({error:true}));
  return true;
});
chrome.tabs.onRemoved.addListener(id => { chrome.storage.session.remove(routeKey(id)); });
