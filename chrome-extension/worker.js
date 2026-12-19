import { DeviceConnection } from './device.js';
import { SharingSession } from './session.js';
import { ManagedSession } from './managed.js';
import { parsePairing, isObject } from './protocol.js';

const panels = new Set();
let session = null;
let commandBusy = false;
let approval = null;
const state = { type: 'state', badge: 'OFF', device: null, busy: false, forgetting: false,
  status: '', origin: '', pendingApproval: null, autoActions: true,
  authorized: false, loggingIn: false, forgetFailed: false, backendUrl: '' };

function send(port, message) {
  try { port.postMessage(message); } catch { panels.delete(port); }
}
function broadcast() {
  state.busy = commandBusy || device.busy;
  state.forgetting = device.forgetting;
  state.forgetFailed = device.forgetFailed;
  state.authorized = device.authorized;
  state.loggingIn = device.loggingIn;
  state.backendUrl = device.backendUrl;
  state.device = device.record ? { ...device.record } : null;
  state.autoActions = device.record?.autoActions ?? session?.autoActions ?? true;
  for (const port of panels) send(port, state);
}
function status(text) { if (text) state.status = text; broadcast(); }
function badge(text) {
  state.badge = text;
  void chrome.action.setBadgeText({ text: text === 'ON' ? 'ON' : '' }).catch(error => status(error.message));
  broadcast();
}
function settleApproval(allow) {
  if (!approval) return;
  const pending = approval;
  approval = null;
  clearTimeout(pending.timer);
  pending.signal.removeEventListener('abort', pending.abort);
  state.pendingApproval = null;
  pending.resolve(allow && Date.now() < pending.expiresAt && !pending.signal.aborted);
  broadcast();
}
function approve(command, prepared, signal) {
  if (signal.aborted) return Promise.resolve(false);
  settleApproval(false);
  const expiresAt = Math.min(Date.now() + 25000, prepared.expires || Infinity);
  return new Promise(resolve => {
    const abort = () => settleApproval(false);
    approval = { resolve, signal, abort, expiresAt,
      timer: setTimeout(abort, Math.max(0, expiresAt - Date.now())) };
    state.pendingApproval = { id: crypto.randomUUID(), action: command.name,
      target: String(prepared.target || command.args.text || command.args.selector || '').slice(0, 80),
      origin: prepared.origin || session?.origin || prepared.target || session?.handle || '',
      destination: command.name === 'browser_navigate' ? command.args.url : '',
      value: command.name === 'browser_type' ? command.args.value : '',
      press_enter: command.args.press_enter === true, expiresAt };
    signal.addEventListener('abort', abort, { once: true });
    status('Review this action. Approval expires after 25 seconds.');
  });
}
async function normalWindow() {
  let focused;
  try { focused = await chrome.windows.getLastFocused({ windowTypes: ['normal'] }); }
  catch { /* No focused normal window; inspect available windows below. */ }
  if (Number.isInteger(focused?.id) && focused.type === 'normal' && !focused.incognito) return focused;
  const windows = await chrome.windows.getAll({ windowTypes: ['normal'] });
  const window = windows.find(item => Number.isInteger(item.id) && item.type === 'normal' && !item.incognito);
  if (!window) throw new Error('Use a normal, non-incognito Chrome window.');
  return window;
}
function sessionView(owned) {
  return {
    approve, status,
    shared(origin) { if (session !== owned()) return; state.origin = origin; badge('ON'); status('Connected. Waiting for TARS…'); },
    stopping(reason) { if (session !== owned()) return; settleApproval(false); badge('OFF'); status(reason); },
    stopped(reason) {
      if (session !== owned()) return;
      session = null;
      state.origin = '';
      badge('OFF');
      status(reason);
      device.schedule();
    },
  };
}
async function startSession(pairing, window, record = null, current = () => true) {
  if (session) throw new Error('Stop the existing connection first.');
  let connecting;
  const view = sessionView(() => connecting);
  if (record) connecting = new ManagedSession(window.id, record.autoActions, pairing, view);
  else {
    const tabs = await chrome.tabs.query({ active: true, windowId: window.id });
    if (tabs.length !== 1 || !Number.isInteger(tabs[0].id) || tabs[0].incognito) {
      throw new Error('Select a normal, non-incognito tab to share.');
    }
    connecting = new SharingSession(tabs[0], pairing, view);
    connecting.autoActions = false;
  }
  if (!current() || session) return;
  session = connecting;
  pairing.code = null;
  status('Connecting privately to TARS…');
  await connecting.start();
  if (connecting.stopped) throw new Error(state.status);
}
const device = new DeviceConnection({
  active: () => Boolean(session) || commandBusy,
  disconnect: async () => {
    if (!session) return '';
    await session.stop('Connection stopped.');
    return state.status;
  },
  forgot: () => { state.autoActions = true; },
  mode: value => { if (session?.managed) session.autoActions = value; settleApproval(false); broadcast(); },
  device: (_record, _busy, message) => status(message),
  pair: async (record, pairing, current) => {
    const window = await normalWindow();
    if (current() && !session) await startSession(pairing, window, record, current);
  },
});
const ready = device.load().catch(error => { status(error.message); throw error; });
// Attach a rejection handler even when no panel is present.
void ready.catch(() => {});
async function wake() {
  try {
    await ready;
    if (!device.loggingIn) await device.statusCheck();
    if (device.record?.enabled && !session) await device.pollIfDue();
  }
  catch (error) { status(error.message); }
}
async function configure() {
  await chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
  await chrome.alarms.create('tars-poll', { periodInMinutes: 0.5 });
}
chrome.runtime.onInstalled.addListener(() => { void configure().catch(error => status(error.message)); });
chrome.runtime.onStartup.addListener(() => { void configure().catch(error => status(error.message)); });
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === 'tars-poll') void wake(); });
chrome.permissions.onRemoved.addListener(() => {
  void ready.then(async () => {
    try { await device.permissions(); }
    catch { await device.stop(); status('HTTPS permissions were removed. Connect explicitly to grant access again.'); }
  }).catch(error => status(error.message));
});
void configure().catch(error => status(error.message));

async function command(message) {
  await ready;
  if (message.type === 'sync') {
    if (!device.loggingIn) {
      try { await device.statusCheck(); }
      catch { device.authorized = false; }
    }
    broadcast(); return;
  }
  if (message.type === 'approval-decision') {
    if (typeof message.allow !== 'boolean' || message.approvalId !== state.pendingApproval?.id) {
      throw new Error('Approval is no longer pending.');
    }
    settleApproval(message.allow);
    return;
  }
  if (message.type === 'set-mode') { await device.setMode(message.autoActions); return; }
  // Stop and Forget invalidate in-flight native operations immediately.
  if (message.type === 'device-stop') { await device.stop(); return; }
  if (['device-forget', 'device-logout', 'device-login-cancel'].includes(message.type)) {
    await device.forget(); return;
  }
  if (commandBusy || device.busy) throw new Error('A connection operation is already in progress.');
  commandBusy = true;
  broadcast();
  try {
    if (message.type === 'device-login') {
      if (session) await device.stop();
      const response = await device.startBrowserLogin(message.autoActions ?? true);
      try { await chrome.tabs.create({ url: response.loginUrl, active: true }); }
      catch { await device.forget(); throw new Error('Could not open browser login. Try Log in again.'); }
    } else if (message.type === 'device-connect') {
      if (session) throw new Error('Stop the existing connection first.');
      const autoActions = message.autoActions ?? true;
      if (typeof autoActions !== 'boolean') throw new Error('Invalid action mode.');
      const epoch = device.epoch;
      await device.permissions();
      if (!device.current(epoch)) throw new Error('Connection cancelled.');
      await device.connect(autoActions);
    } else if (message.type === 'device-resume') {
      await device.resume();
    } else if (message.type === 'legacy-pair') {
      const pairing = parsePairing(message.pairingCode);
      try {
        const stopping = device.stop();
        const epoch = device.epoch;
        await stopping;
        const window = await normalWindow();
        await startSession(pairing, window, null, () => device.current(epoch));
      } finally { pairing.code = null; }
    } else throw new Error('Unknown panel command.');
  } finally { commandBusy = false; broadcast(); device.schedule(); }
}
chrome.runtime.onConnect.addListener(port => {
  if (port.name !== 'tars-panel' || port.sender?.id !== chrome.runtime.id ||
      port.sender?.url !== chrome.runtime.getURL('panel.html')) {
    port.disconnect();
    return;
  }
  panels.add(port);
  broadcast();
  port.onMessage.addListener(message => {
    if (!isObject(message) || !['string', 'number'].includes(typeof message.id) || typeof message.type !== 'string') return;
    void command(message).then(() => send(port, { id: message.id, ok: true, text: state.status }),
      error => { status(error.message); send(port, { id: message.id, ok: false, text: error.message }); });
  });
  port.onDisconnect.addListener(() => { panels.delete(port); });
});
