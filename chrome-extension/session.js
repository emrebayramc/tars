import { post, commandFrom, requireEmpty } from './protocol.js';
import { ActionRunner } from './actions.js';

const originOf = value => {
  let url;
  try { url = new URL(value); } catch { throw new Error('The shared tab is no longer accessible.'); }
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) {
    throw new Error('Share only a normal, credential-free HTTP(S) tab.');
  }
  return url.origin;
};

export class SharingSession {
  constructor(tab, pairing, channel, view) {
    this.tabId = tab.id;
    this.windowId = tab.windowId;
    this.origin = tab.id === null ? '' : originOf(tab.url);
    this.handle = 'shared';
    this.endpoint = pairing.endpoint;
    this.code = pairing.code;
    this.channel = channel;
    this.view = view;
    this.controller = new AbortController();
    this.stopped = false;
    this.token = null;
    this.seen = new Set();
    this.runner = new ActionRunner(this, view.approve);
    this.listeners = [];
  }

  async assertBound() {
    if (this.stopped || this.controller.signal.aborted) throw new Error('Sharing stopped.');
    const [tab, active] = await Promise.all([
      chrome.tabs.get(this.tabId),
      chrome.tabs.query({ active: true, windowId: this.windowId }),
    ]);
    if (this.stopped || tab.incognito || tab.windowId !== this.windowId ||
        !tab.active || active.length !== 1 || active[0].id !== this.tabId ||
        originOf(tab.url) !== this.origin || (tab.pendingUrl && originOf(tab.pendingUrl) !== this.origin)) {
      throw new Error('Sharing ended: active tab, window or original origin changed.');
    }
    return tab;
  }

  listen(event, listener) {
    event.addListener(listener);
    this.listeners.push(() => event.removeListener(listener));
  }

  installListeners() {
    const end = text => { void this.stop(text); };
    this.listen(chrome.tabs.onRemoved, id => {
      if (id === this.tabId) end('Sharing ended: tab closed.');
    });
    this.listen(chrome.tabs.onDetached, id => {
      if (id === this.tabId) end('Sharing ended: tab moved to another window.');
    });
    this.listen(chrome.tabs.onReplaced, (_added, removed) => {
      if (removed === this.tabId) end('Sharing ended: tab replaced.');
    });
    this.listen(chrome.tabs.onActivated, info => {
      if (info.windowId === this.windowId && info.tabId !== this.tabId) end('Sharing ended: active tab changed.');
    });
    this.listen(chrome.tabs.onUpdated, (id, change) => {
      if (id !== this.tabId || (!change.url && !change.status)) return;
      if (change.url) {
        try { if (originOf(change.url) !== this.origin) end('Sharing ended: site origin changed.'); }
        catch { end('Sharing ended: page is no longer HTTP(S).'); }
      }
      void this.assertBound().catch(() => end('Sharing ended: tab permission or origin changed.'));
    });
    this.listen(chrome.permissions.onRemoved, () => end('Sharing ended: extension permission removed.'));
  }

  async assertConnected() { return this.assertBound(); }

  pairingBody() { return { code: this.code, origin: this.origin }; }

  acceptPairing(body) {
    if (Object.keys(body).some(key => key !== 'token')) throw new Error('Invalid pairing response.');
  }

  async start() {
    this.installListeners();
    this.setup = (async () => {
      await this.assertConnected();
      if (this.channel) await this.channel.request('claim', { tabId: this.tabId, managed: this.managed === true });
      await this.assertConnected();
      const body = await post(this.endpoint, '/pair', this.pairingBody(), this.controller.signal);
      this.code = null;
      if (typeof body.token !== 'string' || !body.token || body.token.length > 8192) {
        throw new Error('Invalid pairing response.');
      }
      this.token = body.token;
      // Register even an incompatible managed reply so teardown can revoke its token.
      if (this.channel) await this.channel.request('paired', { endpoint: this.endpoint, token: this.token });
      this.acceptPairing(body);
    })();
    try {
      await this.setup;
      await this.assertConnected();
      this.view.shared(this.managed ? 'All HTTPS websites' : this.origin, this.managed);
      void this.poll();
    } catch (error) {
      await this.stop(error.message);
    } finally {
      this.code = null;
    }
  }

  async authorize(id) {
    requireEmpty(await post(this.endpoint, '/authorize', { token: this.token, id }, this.controller.signal));
  }

  async idle() {
    if (this.controller.signal.aborted) return;
    await new Promise(resolve => {
      const signal = this.controller.signal;
      const done = () => { clearTimeout(timer); signal.removeEventListener('abort', done); resolve(); };
      const timer = setTimeout(done, 200);
      signal.addEventListener('abort', done, { once: true });
    });
  }

  async poll() {
    try {
      while (!this.stopped) {
        await this.assertConnected();
        const body = await post(this.endpoint, '/next', { token: this.token }, this.controller.signal);
        const command = commandFrom(body);
        if (!command) { await this.idle(); continue; }
        if (this.seen.has(command.id) || this.seen.size >= 10000) {
          throw new Error('Duplicate action or session limit reached; no actions retried.');
        }
        this.seen.add(command.id);
        const result = await this.runner.run(command);
        await this.assertConnected();
        requireEmpty(await post(this.endpoint, '/result', {
          token: this.token, id: command.id, ok: result.ok, text: result.text.slice(0, 12000),
        }, this.controller.signal));
        this.view.status(result.ok ? 'Action reported. Waiting for TARS…' : result.text);
        // A rejected action is not a disconnected session; never retry it.
      }
    } catch (error) {
      if (!this.stopped) await this.stop(error.message || 'Sharing failed.');
    }
  }

  stop(reason = 'Sharing stopped.') {
    if (this.stopping) return this.stopping;
    this.stopped = true;
    this.controller.abort();
    this.code = null;
    for (const remove of this.listeners.splice(0)) remove();
    this.view.stopping(reason);
    this.stopping = (async () => {
      // Wait for any delivered pairing response to register its token before release.
      try { await this.setup; } catch { /* The original failure is shown in the panel. */ }
      let finalReason = reason;
      try {
        if (this.channel) await this.channel.request('release');
        else if (this.token) requireEmpty(await post(this.endpoint, '/stop',
          { token: this.token }, new AbortController().signal));
      }
      catch { finalReason += ' Server stop was not confirmed.'; }
      this.token = null;
      this.seen.clear();
      this.clearManaged?.();
      this.view.stopped(finalReason);
    })();
    return this.stopping;
  }
}

export async function currentShareableTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tabs.length !== 1 || !Number.isInteger(tabs[0].id) || tabs[0].incognito) {
    throw new Error('Select a normal, non-incognito tab to share.');
  }
  originOf(tabs[0].url);
  return tabs[0];
}
