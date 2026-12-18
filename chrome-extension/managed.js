import { SharingSession } from './session.js';
import { ActionRunner } from './actions.js';
import { ALL_HTTPS_PATTERNS, MANAGED_SCOPE, scopedUrl } from './origins.js';

export class ManagedSession extends SharingSession {
  constructor(windowId, autoActions, pairing, channel, view) {
    super({ id: null, windowId }, pairing, channel, view);
    this.managed = true;
    this.autoActions = autoActions;
    this.tabs = new Map();
    this.handle = null;
    this.sequence = 0;
    this.runner = new ManagedActions(this, view.approve);
  }

  pairingBody() {
    return { code: this.code, managedScope: MANAGED_SCOPE, autoActions: this.autoActions };
  }

  acceptPairing(body) {
    if (body.managed !== true || Object.keys(body).some(key => !['token', 'managed'].includes(key))) {
      throw new Error('Server did not accept managed mode. Update the connection owner; no tabs were opened.');
    }
  }

  async assertConnected() {
    if (this.stopped || this.controller.signal.aborted) throw new Error('Sharing stopped.');
    const [window, granted] = await Promise.all([
      chrome.windows.get(this.windowId),
      chrome.permissions.contains({ origins: ALL_HTTPS_PATTERNS }),
    ]);
    if (this.stopped || this.controller.signal.aborted || window.incognito || window.type !== 'normal' || !granted) {
      throw new Error('Managed connection lost its window or HTTPS permissions.');
    }
  }

  async boundTab(handle) {
    await this.assertConnected();
    const id = this.tabs.get(handle);
    if (!Number.isInteger(id)) throw new Error('Select an existing managed handle; unrelated tabs are excluded.');
    const tab = await chrome.tabs.get(id);
    if (this.stopped || this.controller.signal.aborted) throw new Error('Sharing stopped.');
    if (this.tabs.get(handle) !== id || tab.incognito || tab.windowId !== this.windowId) {
      throw new Error('Managed tab moved or became inaccessible.');
    }
    const url = scopedUrl(tab.url);
    // Never inject while a redirect or navigation is pending, even to an approved site.
    if (tab.pendingUrl && tab.pendingUrl !== tab.url) throw new Error('Managed tab is navigating; no page access allowed.');
    return { tab, origin: url.origin };
  }

  async assertBound() {
    const { tab, origin } = await this.boundTab(this.handle);
    this.tabId = tab.id;
    this.origin = origin;
    return tab;
  }

  navigationUrl(args) {
    if (Object.hasOwn(args, 'tab_id') && args.tab_id !== 'new') {
      throw new Error('Navigation accepts only tab_id "new", or no tab_id for the selected tab.');
    }
    return scopedUrl(args.url);
  }

  installListeners() {
    const forget = id => {
      for (const [handle, tabId] of this.tabs) {
        if (tabId !== id) continue;
        this.tabs.delete(handle);
        if (this.handle === handle) { this.handle = null; this.tabId = null; }
      }
    };
    this.listen(chrome.tabs.onRemoved, forget);
    this.listen(chrome.tabs.onDetached, forget);
    this.listen(chrome.tabs.onReplaced, (_added, removed) => forget(removed));
    // Active-tab changes do not change the selected managed handle or connection.
    this.listen(chrome.permissions.onRemoved, () => {
      void this.assertConnected().catch(error => this.stop(error.message));
    });
    this.listen(chrome.windows.onRemoved, id => {
      if (id === this.windowId) void this.stop('Managed window closed.');
    });
  }

  clearManaged() {
    this.tabs.clear();
    this.handle = null;
    this.tabId = null;
    this.autoActions = false;
  }
}

class ManagedActions extends ActionRunner {
  async run(command) {
    // Scope/argument failures before dispatch suspend only this command, so a
    // redirected tab cannot prevent opening a fresh approved tab or listing handles.
    try {
      this.validate(command);
      await this.session.assertConnected();
      if (!['browser_tabs', 'browser_select_tab'].includes(command.name) &&
          !(command.name === 'browser_navigate' && command.args.tab_id === 'new')) {
        await this.session.assertBound();
      }
      if (command.name === 'browser_select_tab') await this.session.boundTab(command.args.tab_id);
    } catch (error) { return { ok: false, text: error.message, fatal: false }; }
    if (command.name === 'browser_snapshot') {
      try { return await this.execute(command); }
      catch (error) {
        // Reads have no uncertain write outcome. Keep other handles usable after
        // navigation races, but still end the connection on window/permission loss.
        try { await this.session.assertConnected(); }
        catch (connectionError) { return { ok: false, text: connectionError.message }; }
        return { ok: false, text: error.message, fatal: false };
      }
    }
    return super.run(command);
  }

  async execute(command) {
    const session = this.session;
    if (command.name === 'browser_tabs') {
      await session.assertConnected();
      const tabs = [];
      for (const handle of session.tabs.keys()) {
        try {
          const { origin } = await session.boundTab(handle);
          tabs.push({ tab_id: handle, origin, active: handle === session.handle });
        } catch {
          // Do not expose URLs/titles from non-HTTPS redirects or unrelated tabs.
          tabs.push({ tab_id: handle, active: handle === session.handle, blocked: true });
        }
      }
      return { ok: true, text: JSON.stringify(tabs) };
    }
    if (command.name === 'browser_select_tab') {
      const handle = command.args.tab_id;
      await session.boundTab(handle);
      await session.authorize(command.id);
      if (!session.autoActions && !await this.approve(command,
        { target: handle }, session.controller.signal)) {
        return { ok: false, text: 'Action declined or approval expired.', fatal: false };
      }
      await session.authorize(command.id);
      const { tab, origin } = await session.boundTab(handle);
      await chrome.tabs.update(tab.id, { active: true });
      session.handle = handle;
      session.tabId = tab.id;
      session.origin = origin;
      await session.assertBound();
      return { ok: true, text: `Selected ${handle}.` };
    }
    if (command.name === 'browser_navigate') {
      const url = session.navigationUrl(command.args);
      const opening = command.args.tab_id === 'new';
      if (!opening) await session.assertBound();
      await session.authorize(command.id);
      if (!session.autoActions && !await this.approve(command,
        { target: url.origin }, session.controller.signal)) {
        return { ok: false, text: 'Action declined or approval expired.', fatal: false };
      }
      await session.authorize(command.id);
      await session.assertConnected();
      if (opening) {
        const handle = `managed-${++session.sequence}`;
        const tab = await chrome.tabs.create({ windowId: session.windowId, url: url.href, active: true });
        if (!Number.isInteger(tab.id) || session.stopped || session.controller.signal.aborted) {
          throw new Error('Tab creation outcome unknown or connection stopped; do not retry.');
        }
        // Only the direct create result is registered; popups and replacements never are.
        session.tabs.set(handle, tab.id);
        session.handle = handle;
        session.tabId = tab.id;
        session.origin = url.origin;
        return { ok: true, text: `Opened and selected ${handle}; navigation requested to ${url.origin}. Page outcome not confirmed.` };
      }
      const tab = await session.assertBound();
      await chrome.tabs.update(tab.id, { url: url.href });
      return { ok: true, text: `Navigation requested on ${session.handle} to ${url.origin}. Page outcome not confirmed.` };
    }
    return super.execute(command);
  }
}
