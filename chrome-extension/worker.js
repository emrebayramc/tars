import { post, requireEmpty } from './protocol.js';

// The panel owns execution; this worker owns one ephemeral lease and teardown.
let owner = null;
let deviceOwner = null;

async function configurePanel() {
  await chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
}
chrome.runtime.onInstalled.addListener(() => { void configurePanel(); });
chrome.runtime.onStartup.addListener(() => { void configurePanel(); });
void configurePanel();

async function release(port) {
  if (owner?.port !== port) return;
  const previous = owner;
  owner = null;
  await chrome.action.setBadgeText({ ...(previous.tabId === null ? {} : { tabId: previous.tabId }), text: '' }).catch(() => {});
  if (!previous.token) return;
  try {
    requireEmpty(await post(previous.endpoint, '/stop', { token: previous.token }, new AbortController().signal));
  } finally {
    previous.token = null;
  }
}

chrome.runtime.onConnect.addListener(port => {
  if (port.name !== 'tars-panel' || port.sender?.id !== chrome.runtime.id ||
      port.sender?.url !== chrome.runtime.getURL('panel.html')) {
    port.disconnect();
    return;
  }
  port.onMessage.addListener(async message => {
    const reply = (ok, text = '') => {
      try { port.postMessage({ id: message.id, ok, text }); } catch { /* Panel closed. */ }
    };
    try {
      if (message.type === 'ping') {
        reply(true);
        return;
      }
      if (message.type === 'device-claim') {
        if (deviceOwner && deviceOwner !== port) {
          throw new Error('Another TARS side panel owns this device. Close it, then reopen this panel.');
        }
        deviceOwner = port;
      } else if (message.type === 'claim') {
        if (owner) throw new Error('Stop the existing sharing session first.');
        if (!(message.managed === true && message.tabId === null) && !Number.isInteger(message.tabId)) {
          throw new Error('Invalid tab.');
        }
        owner = { port, tabId: message.tabId, token: null, endpoint: null };
      } else if (message.type === 'paired') {
        if (owner?.port !== port || owner.token) throw new Error('Sharing lease lost.');
        if (!/^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(message.endpoint) ||
            typeof message.token !== 'string' || !message.token || message.token.length > 8192) {
          throw new Error('Invalid pairing response.');
        }
        owner.endpoint = message.endpoint;
        owner.token = message.token;
        const target = owner.tabId === null ? {} : { tabId: owner.tabId };
        await chrome.action.setBadgeBackgroundColor({ ...target, color: '#087F6B' });
        await chrome.action.setBadgeText({ ...target, text: 'ON' });
      } else if (message.type === 'release') {
        await release(port);
      } else {
        throw new Error('Unknown panel message.');
      }
      reply(true);
    } catch (error) {
      reply(false, message.type === 'release' ? 'Stopped locally; server stop was not confirmed.' : error.message);
    }
  });
  port.onDisconnect.addListener(() => {
    if (deviceOwner === port) deviceOwner = null;
    void release(port).catch(() => { console.warn('TARS stopped locally; server stop was not confirmed.'); });
  });
});
