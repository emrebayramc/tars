import { MANAGED_SCOPE, ALL_HTTPS_PATTERNS } from './origins.js';
import { parsePairing, isObject } from './protocol.js';
import { backendURL } from './chat.js';

const key = 'tarsDevice';
const host = 'com.tars.chrome';

// The worker owns native requests. Codes and tab registries stay ephemeral.
export class DeviceConnection {
  constructor(view) {
    this.view = view;
    this.record = null;
    this.epoch = 0;
    this.timer = null;
    this.closed = false;
    this.delay = 3000;
    this.nextPollAt = 0;
    this.writes = Promise.resolve();
    this.nativeCalls = Promise.resolve();
    this.pending = 0;
    this.forgetting = false;
    this.forgetFailed = false;
    this.authorized = false;
    this.backendUrl = '';
    this.loggingIn = false;
    this.loginTimer = null;
    this.loginDeadline = 0;
    this.identity = Array.from(crypto.getRandomValues(new Uint8Array(32)),
      byte => byte.toString(16).padStart(2, '0')).join('');
  }

  get busy() { return this.pending > 0; }

  async load() {
    await chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });
    const stored = (await chrome.storage.local.get(key))[key];
    let message = 'Log in to TARS.';
    if (stored !== undefined) {
      if (!isObject(stored) || typeof stored.deviceId !== 'string' || !/^[0-9a-f]{64}$/.test(stored.deviceId) ||
          stored.consent !== true || typeof stored.enabled !== 'boolean' ||
          (typeof stored.autoActions !== 'boolean' && typeof stored.allowFills !== 'boolean')) {
        throw new Error('Saved device settings are invalid. Clear this extension’s local data to reset.');
      }
      if (!Object.hasOwn(stored, 'scope') && typeof stored.allowFills === 'boolean' && Array.isArray(stored.origins) &&
          stored.origins.length >= 1 && stored.origins.length <= 8 &&
          stored.origins.every(origin => typeof origin === 'string') &&
          new Set(stored.origins).size === stored.origins.length) {
        if (Object.keys(stored).some(name => !['deviceId', 'origins', 'allowFills', 'consent', 'enabled'].includes(name))) {
          throw new Error('Saved device settings are invalid. Clear this extension’s local data to reset.');
        }
        // Validate only for retirement; these origins never become a live grant.
        for (const origin of stored.origins) {
          let url;
          try { url = new URL(origin); }
          catch { throw new Error('Saved device settings are invalid. Clear this extension’s local data to reset.'); }
          if (url.protocol !== 'https:' || url.port || url.username || url.password ||
              origin.includes('*') || url.origin !== origin) {
            throw new Error('Saved device settings are invalid. Clear this extension’s local data to reset.');
          }
        }
        // Per-site consent cannot be upgraded to all HTTPS access.
        await chrome.storage.local.remove(key);
        message = 'Log in to TARS.';
      } else {
        if (stored.scope !== MANAGED_SCOPE || Object.hasOwn(stored, 'origins') ||
            Object.keys(stored).some(name => !['deviceId', 'scope', 'allowFills', 'autoActions', 'consent', 'enabled'].includes(name))) {
          throw new Error('Saved device settings are invalid. Clear this extension’s local data to reset.');
        }
        if (Object.hasOwn(stored, 'allowFills')) {
          if (typeof stored.allowFills !== 'boolean' || Object.hasOwn(stored, 'autoActions')) {
            throw new Error('Saved device settings are invalid. Clear this extension’s local data to reset.');
          }
          await chrome.storage.local.remove(key);
        } else {
          this.record = { deviceId: stored.deviceId, scope: MANAGED_SCOPE,
            autoActions: stored.autoActions, consent: true, enabled: stored.enabled };
        }
      }
    }
    if (this.closed) return;
    this.render(message);
    try { await this.statusCheck(); }
    catch { this.authorized = false; this.render(); }
    this.schedule();
  }

  render(message) { this.view.device(this.record, this.busy, message); }

  save() {
    const snapshot = this.record ? { ...this.record } : null;
    const write = this.writes.then(() => snapshot ? chrome.storage.local.set({ [key]: snapshot }) :
      chrome.storage.local.remove(key));
    this.writes = write.catch(() => {});
    return write;
  }

  invalidate() {
    clearTimeout(this.timer);
    clearTimeout(this.loginTimer);
    this.loggingIn = false;
    this.timer = null;
    this.loginTimer = null;
    this.nextPollAt = 0;
    return ++this.epoch;
  }

  current(epoch) { return !this.closed && epoch === this.epoch; }

  async native(request, epoch = null) {
    // Serialize host side effects: Forget must follow an already dispatched Connect.
    const call = this.nativeCalls.then(async () => {
      if (epoch !== null && !this.current(epoch)) return { ok: true };
      let response;
      try { response = await chrome.runtime.sendNativeMessage(host, request); }
      catch (error) {
        // Match only known Chrome errors; never echo raw errors or native pairing data.
        switch (error?.message) {
          case 'Access to the specified native messaging host is forbidden.': {
            const id = chrome.runtime.id;
            if (typeof id === 'string' && /^[a-p]{32}$/.test(id)) {
              throw new Error(`This extension ID (${id}) is not authorized by com.tars.chrome. Re-run: python -m tars.chrome_native.install --extension-id ${id} --enable (or pass your exact unpacked --extension-dir).`);
            }
            throw new Error('This extension is not authorized by com.tars.chrome. Re-run python -m tars.chrome_native.install --enable with your exact unpacked --extension-dir.');
          }
          case 'Specified native messaging host not found.':
            throw new Error('com.tars.chrome is not installed for this Chrome user. Install it with python -m tars.chrome_native.install --enable using your extension ID or exact unpacked --extension-dir.');
          case 'Native host has exited.':
          case 'Error when communicating with the native messaging host.':
            throw new Error('The com.tars.chrome native host exited unexpectedly before replying. Check the installed Python interpreter and source checkout.');
          default:
            throw new Error('Cannot reach the TARS Mac host. Install/enable com.tars.chrome, then Resume or Connect.');
        }
      }
      const fields = request.action === 'status' ? ['ok', 'authorized', 'backendUrl'] :
        request.action === 'login' ? ['ok', 'loginUrl', 'backendUrl'] : ['ok', 'pairingCode'];
      if (isObject(response) && response.ok === false &&
          response.error === 'No running local TARS backend found. Start tars serve first.') {
        throw new Error(response.error);
      }
      if (!isObject(response) || response.ok !== true ||
          Object.keys(response).some(name => !fields.includes(name)) ||
          (request.action === 'status' && (typeof response.authorized !== 'boolean' || typeof response.backendUrl !== 'string')) ||
          (request.action === 'login' && (typeof response.loginUrl !== 'string' || typeof response.backendUrl !== 'string')) ||
          (Object.hasOwn(response, 'pairingCode') &&
            (request.action !== 'poll' || typeof response.pairingCode !== 'string'))) {
        // Never surface raw host responses: they may contain private pairing data.
        throw new Error('TARS Mac host did not accept the request. Check its installation or confirmation, then retry explicitly.');
      }
      return response;
    });
    this.nativeCalls = call.then(() => {}, () => {});
    return call;
  }

  async statusCheck(epoch = this.epoch) {
    const response = await this.native({ action: 'status', deviceId: this.record?.deviceId || this.identity,
      scope: MANAGED_SCOPE, autoActions: this.record?.autoActions ?? true }, epoch);
    if (!this.current(epoch)) return false;
    this.backendUrl = response.backendUrl ? backendURL(response.backendUrl) : '';
    // A failed log out stays recoverable even if the native grant still exists.
    this.authorized = !this.forgetting && !this.forgetFailed && response.authorized;
    if (!this.authorized && this.record?.enabled) {
      this.record.enabled = false;
      await this.save();
    }
    if (this.record?.enabled) {
      try { await this.permissions(); }
      catch { this.record.enabled = false; await this.save(); }
    }
    this.render();
    return this.authorized;
  }

  async startBrowserLogin(autoActions = true) {
    if (typeof autoActions !== 'boolean' || this.busy || this.closed || this.loggingIn) {
      throw new Error('Login is already in progress or unavailable.');
    }
    const epoch = this.invalidate();
    this.forgetFailed = false;
    this.pending++;
    try {
      await this.permissions();
      if (!this.current(epoch)) throw new Error('Login cancelled.');
      this.record = { deviceId: this.record?.deviceId || this.identity, scope: MANAGED_SCOPE,
        autoActions, consent: true, enabled: false };
      this.authorized = false;
      await this.save();
      const response = await this.native({ action: 'login', deviceId: this.record.deviceId,
        scope: MANAGED_SCOPE, autoActions }, epoch);
      if (!this.current(epoch)) throw new Error('Login cancelled.');
      const base = backendURL(response.backendUrl);
      const url = new URL(response.loginUrl);
      const state = url.searchParams.get('state');
      if (!/^[0-9a-f]{64}$/.test(state || '') || response.loginUrl !== `${base}/connect?state=${state}`) {
        throw new Error('Invalid browser login address.');
      }
      this.backendUrl = base;
      this.loggingIn = true;
      this.loginDeadline = Date.now() + 120000;
      this.loginTimer = setTimeout(() => { void this.pollLogin(epoch); }, 1500);
      return response;
    } finally { this.pending--; this.render(); }
  }

  async pollLogin(epoch) {
    if (!this.current(epoch) || !this.loggingIn) return;
    try {
      if (Date.now() >= this.loginDeadline) { this.loggingIn = false; this.render(); return; }
      if (await this.statusCheck(epoch)) {
        if (!this.current(epoch)) return;
        await this.permissions();
        if (!this.current(epoch)) return;
        this.record.enabled = true;
        this.loggingIn = false;
        await this.save();
        if (!this.current(epoch)) return;
        this.render();
        await this.pollIfDue();
        return;
      }
      if (this.current(epoch)) this.loginTimer = setTimeout(() => { void this.pollLogin(epoch); }, 1500);
    } catch {
      if (this.current(epoch)) { this.loggingIn = false; this.render(); }
    }
  }

  async permissions() {
    if (!await chrome.permissions.contains({ origins: ALL_HTTPS_PATTERNS })) {
      throw new Error('HTTPS permissions are missing. Stop and reconnect explicitly to grant them.');
    }
  }

  async connect(autoActions = true) {
    if (this.busy || this.record?.enabled || this.closed) return;
    const epoch = this.invalidate();
    this.forgetFailed = false;
    this.pending++;
    this.render('Grant HTTPS permissions, then confirm this device in the TARS Mac host once.');
    try {
      await this.permissions();
      if (!this.current(epoch)) return;
      const deviceId = this.record?.deviceId || Array.from(crypto.getRandomValues(new Uint8Array(32)),
        byte => byte.toString(16).padStart(2, '0')).join('');
      this.record = { deviceId, scope: MANAGED_SCOPE, autoActions, consent: true, enabled: false };
      this.render('Confirm all HTTPS access in the TARS Mac host…');
      await this.save();
      if (!this.current(epoch)) return;
      await this.permissions();
      if (!this.current(epoch)) return;
      await this.native({ action: 'connect', deviceId, scope: MANAGED_SCOPE, autoActions }, epoch);
      if (!this.current(epoch)) return;
      this.record.enabled = true;
      this.authorized = true;
      this.nextPollAt = 0;
      await this.save();
      if (this.current(epoch)) this.render('Device connected. Waiting for a TARS session…');
    } catch (error) {
      if (this.current(epoch)) {
        if (this.record) this.record.enabled = false;
        this.render(error.message);
        throw error;
      }
    } finally {
      this.pending--;
      if (!this.closed) { this.render(); this.schedule(); }
    }
  }

  async setMode(autoActions) {
    if (typeof autoActions !== 'boolean') throw new Error('Invalid action mode.');
    if (!this.record || this.busy || this.forgetting) throw new Error('Connect a device first, or wait for the current operation.');
    if (autoActions === this.record.autoActions) return;
    if (!autoActions) {
      this.record.autoActions = false;
      const persisted = this.save();
      this.view.mode(false);
      await persisted;
      this.render();
      return;
    }
    const epoch = this.invalidate();
    const record = this.record;
    this.pending++;
    this.render('Confirm automatic actions in the TARS Mac host…');
    try {
      await this.permissions();
      await this.native({ action: 'connect', deviceId: record.deviceId,
        scope: MANAGED_SCOPE, autoActions: true }, epoch);
      if (!this.current(epoch) || this.record !== record) return;
      record.autoActions = true;
      await this.save();
      this.view.mode(true);
    } finally {
      this.pending--;
      this.render();
      this.schedule();
    }
  }

  async stop() {
    this.invalidate();
    if (this.record) this.record.enabled = false;
    this.render('Reconnect disabled. Stopping the current connection…');
    // Persist immediately, even when a native call cannot be cancelled.
    const persisted = this.save();
    const reason = await this.view.disconnect();
    await persisted;
    if (!this.closed) this.render(`Reconnect disabled. ${reason || 'Resume uses only the saved HTTPS consent.'}`);
  }

  async resume() {
    if (!this.record || this.busy || this.closed) return;
    const epoch = this.invalidate();
    this.pending++;
    this.render('Checking saved HTTPS permissions…');
    try {
      await this.permissions();
      if (!await this.statusCheck(epoch)) throw new Error('Log in again to authorize this device.');
      if (!this.current(epoch)) return;
      this.record.enabled = true;
      this.nextPollAt = 0;
      await this.save();
      if (!this.current(epoch)) return;
      this.render('Reconnect enabled. Waiting for a TARS session…');
      this.schedule();
    } catch (error) {
      if (this.current(epoch)) { this.record.enabled = false; this.render(error.message); throw error; }
    } finally {
      this.pending--;
      if (!this.closed) { this.render(); this.schedule(); }
    }
  }

  async forget() {
    if (this.closed || this.forgetting || !this.record) return;
    const epoch = this.invalidate();
    const record = this.record;
    this.forgetting = true;
    this.record.enabled = false;
    this.authorized = false;
    this.pending++;
    this.render('Stopping the current connection before forgetting device…');
    let stage = 'disconnect';
    let stopped = '';
    try {
      stopped = await this.view.disconnect();
      stage = 'persist';
      await this.save();
      stage = 'native';
      await this.native({ action: 'forget', deviceId: record.deviceId });
      if (this.closed || this.record !== record) return;
      stage = 'remove';
      this.record = null;
      try { await this.save(); }
      catch (error) { this.record = record; throw error; }
      this.forgetFailed = false;
      this.view.forgot();
      this.render('Device forgotten. Chrome site permissions remain; remove them in extension settings if desired.');
    } catch {
      if (this.current(epoch)) {
        this.forgetFailed = true;
        const failure = {
          disconnect: 'Current connection teardown failed. Reconnect is stopped in this panel, but the saved setting may still enable it.',
          persist: 'Could not save reconnect as disabled; the saved setting may still enable it.',
          native: 'Saved reconnect is disabled, but the Mac host did not confirm forgetting this device.',
          remove: 'The Mac host forgot this device, but clearing its saved Chrome settings failed. Saved reconnect is disabled.',
        }[stage];
        const teardown = stage === 'disconnect' ? '' : `${stopped || 'Current connection stopped locally.'} `;
        const message = `${teardown}${failure} Device identity retained; retry Forget device.`;
        this.render(message);
        throw new Error(message);
      }
    } finally {
      this.forgetting = false;
      this.pending--;
      if (!this.closed) this.render();
    }
  }

  schedule() {
    clearTimeout(this.timer);
    this.timer = null;
    if (this.closed || !this.record?.enabled || this.busy) return;
    const now = Date.now();
    // Alarm wakes must preserve the deadline already set for this retry.
    if (this.nextPollAt <= now) this.nextPollAt = now + this.delay;
    this.timer = setTimeout(() => { void this.pollIfDue(); }, this.nextPollAt - now);
  }

  async pollIfDue() {
    if (this.closed || !this.record?.enabled || this.busy) return;
    if (Date.now() < this.nextPollAt) { this.schedule(); return; }
    await this.poll();
  }

  async poll() {
    if (this.closed || !this.record?.enabled || this.busy) return;
    clearTimeout(this.timer);
    this.timer = null;
    this.nextPollAt = 0;
    const epoch = this.epoch;
    const record = this.record;
    this.pending++;
    try {
      await this.permissions();
      if (this.view.active()) return;
      if (!this.current(epoch)) return;
      const response = await this.native({ action: 'poll', deviceId: record.deviceId,
        scope: MANAGED_SCOPE, autoActions: record.autoActions }, epoch);
      if (!this.current(epoch)) { response.pairingCode = null; return; }
      if (response.pairingCode) {
        let pairing;
        try { pairing = parsePairing(response.pairingCode); }
        catch { throw new Error('TARS Mac host returned an invalid private pairing code.'); }
        finally { response.pairingCode = null; }
        try {
          await this.permissions();
          if (!this.current(epoch)) return;
          await this.view.pair(record, pairing, () => this.current(epoch));
        } finally { pairing.code = null; }
      }
      if (this.current(epoch)) {
        this.delay = 3000;
        this.nextPollAt = 0;
      }
    } catch (error) {
      if (this.current(epoch)) {
        this.render(error.message);
        this.delay = Math.min(this.delay * 2, 30000);
      }
    } finally {
      this.pending--;
      if (!this.closed) { this.render(); this.schedule(); }
    }
  }

  dispose() { this.closed = true; this.invalidate(); }
}
