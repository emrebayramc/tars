import { PanelChannel } from './channel.js';
import { parsePairing } from './protocol.js';
import { SharingSession, currentShareableTab } from './session.js';
import { ManagedSession } from './managed.js';
import { managedOrigins, hostPatterns } from './origins.js';
import { DeviceConnection } from './device.js';

const $ = id => document.getElementById(id);
let session = null;
let approval = null;
let busy = false;
let ready = false;
let closing = false;
let device = null;
const status = text => { $('status').textContent = text; };

function settleApproval(allowed) {
  if (!approval) return;
  const pending = approval;
  approval = null;
  clearInterval(pending.timer);
  pending.signal.removeEventListener('abort', pending.abort);
  $('approval').hidden = true;
  $('details').replaceChildren();
  pending.resolve(allowed && Date.now() < pending.expires && !pending.signal.aborted);
}

function detail(name, value) {
  const term = document.createElement('dt');
  const description = document.createElement('dd');
  term.textContent = name;
  description.textContent = String(value);
  $('details').append(term, description);
}

function approve(command, prepared, signal) {
  if (signal.aborted) return Promise.resolve(false);
  settleApproval(false);
  $('details').replaceChildren();
  detail('Action', command.name.replace('browser_', ''));
  detail(session.managed ? 'Managed handle / origin' : 'Shared origin',
    session.managed ? `${session.handle} / ${session.origin}` : session.origin);
  detail('Resolved target', prepared.target);
  if (prepared.selector) detail('Resolved selector', prepared.selector);
  if (command.args.selector) detail('Requested selector', command.args.selector);
  if (command.args.text) detail('Requested text / label', command.args.text);
  if (command.args.label) detail('Requested label', command.args.label);
  if (command.name === 'browser_type') {
    detail('Text to type', command.args.value);
    detail('Enter', command.args.press_enter ? 'Dispatch synthetic Enter (not native submission)' : 'Do not press Enter');
  }
  if (command.name === 'browser_navigate') detail('Destination', command.args.url);
  $('approval').hidden = false;
  status('Review this one action. Page changes invalidate approval.');
  $('decline').focus();
  return new Promise(resolve => {
    const expires = Math.min(Date.now() + 25000, prepared.expires || Infinity);
    const abort = () => settleApproval(false);
    const timer = setInterval(() => {
      const seconds = Math.max(0, Math.ceil((expires - Date.now()) / 1000));
      $('countdown').textContent = `${seconds}s`;
      if (!seconds) settleApproval(false);
    }, 200);
    approval = { resolve, expires, timer, signal, abort };
    $('countdown').textContent = `${Math.max(0, Math.ceil((expires - Date.now()) / 1000))}s`;
    signal.addEventListener('abort', abort, { once: true });
  });
}

const channel = new PanelChannel(() => {
  device?.dispose();
  if (session) void session.stop('Sharing ended: extension connection closed.');
  $('connect').disabled = true;
  $('resume').disabled = true;
  $('share').disabled = true;
  status('Extension connection closed. Reopen this panel to reconnect.');
});

const view = {
  approve, status,
  shared(origin, managed = false) {
    $('badge').textContent = 'ON';
    $('badge').classList.add('on');
    $('site').textContent = origin;
    status(managed ? 'Managed sites approved. No existing tabs shared. Waiting for TARS…' :
      'Sharing this tab only. Waiting for TARS…');
  },
  stopping(reason) {
    settleApproval(false);
    $('badge').textContent = 'OFF';
    $('badge').classList.remove('on');
    $('site').textContent = 'No site shared';
    $('stop').disabled = true;
    status(reason);
  },
  stopped(reason) {
    session = null;
    busy = false;
    $('pair-form').hidden = false;
    $('pairing').value = '';
    $('stop').disabled = false;
    $('share').disabled = channel.closed || !ready;
    status(reason);
    device?.render();
  },
};

device = new DeviceConnection({
  active: () => Boolean(session) || busy || channel.closed,
  disconnect: async () => {
    if (!session) return '';
    await session.stop('Connection stopped.');
    return $('status').textContent;
  },
  forgot: () => { $('origins').value = ''; $('allow-fills').checked = false; },
  device(record, pending, message) {
    const enabled = record?.enabled === true;
    $('connect').disabled = !ready || channel.closed || pending || enabled || Boolean(session);
    $('resume').hidden = !record || enabled;
    $('resume').disabled = !ready || channel.closed || pending || Boolean(session);
    $('forget').hidden = !record;
    $('forget').disabled = !ready || device.forgetting;
    $('stop').hidden = !enabled && !session && !pending;
    $('origins').disabled = enabled || pending || Boolean(session);
    $('allow-fills').disabled = enabled || pending || Boolean(session);
    $('share').disabled = !ready || channel.closed || pending || busy || Boolean(session);
    if (record) {
      $('origins').value = record.origins.join('\n');
      $('allow-fills').checked = record.allowFills;
      if (!session) $('site').textContent = `${enabled ? 'Reconnect enabled' : 'Reconnect stopped'}\n${record.origins.join('\n')}`;
    } else if (!session) {
      $('site').textContent = 'No device connected';
    }
    if (message) status(message);
  },
  async pair(record, pairing, current) {
    const window = await chrome.windows.getCurrent();
    if (!current() || channel.closed || session || closing) return;
    if (!Number.isInteger(window.id) || window.incognito || window.type !== 'normal') {
      throw new Error('Use a normal, non-incognito Chrome window.');
    }
    const connecting = new ManagedSession(window.id, record.origins, record.allowFills, pairing, channel, view);
    session = connecting;
    pairing.code = null;
    $('stop').hidden = false;
    device.render();
    status('Connecting privately to your TARS session…');
    await connecting.start();
    if (current() && connecting.stopped) {
      throw new Error('Private pairing failed. Reconnect remains enabled; waiting for a fresh pending TARS session.');
    }
  },
});

const report = operation => { void operation.catch(error => status(error.message || 'Connection failed.')); };
$('connect-form').addEventListener('submit', event => {
  event.preventDefault();
  if (!ready || device.busy || device.record?.enabled || session || channel.closed) return;
  try {
    const origins = managedOrigins($('origins').value);
    const allowFills = $('allow-fills').checked;
    // The only site-grant request is made directly in this human gesture.
    const permissionRequest = chrome.permissions.request({ origins: hostPatterns(origins) });
    report(device.connect(origins, allowFills, permissionRequest));
  } catch (error) { status(error.message); }
});
$('resume').addEventListener('click', () => report(device.resume()));
$('forget').addEventListener('click', () => report(device.forget()));
$('stop').addEventListener('click', () => report(device.stop()));

$('pair-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!ready || busy || session || device.busy || channel.closed) return;
  busy = true;
  $('share').disabled = true;
  let pairing;
  try {
    pairing = parsePairing($('pairing').value);
    $('pairing').value = '';
    // Manual legacy sharing explicitly disables automatic managed reconnect.
    const stopping = device.stop();
    const epoch = device.epoch;
    await stopping;
    if (closing || channel.closed || epoch !== device.epoch) return;
    busy = true;
    const tab = await currentShareableTab();
    if (closing || channel.closed || epoch !== device.epoch) return;
    session = new SharingSession(tab, pairing, channel, view);
    pairing.code = null;
    $('pair-form').hidden = true;
    $('stop').hidden = false;
    status('Pairing with your local server…');
    await session.start();
  } catch (error) {
    if (session) await session.stop(error.message);
    else status(error.message || 'Could not start sharing.');
  } finally {
    if (pairing) pairing.code = null;
    $('pairing').value = '';
    busy = false;
    device.render();
  }
});
report(channel.request('device-claim').then(() => device.load()).then(() => {
  if (closing || channel.closed) return;
  ready = true;
  device.render('Ready. Connect this Mac once, or wait for a TARS session if reconnect is enabled.');
}));
$('allow').addEventListener('click', () => settleApproval(true));
$('decline').addEventListener('click', () => settleApproval(false));
window.addEventListener('pagehide', () => {
  closing = true;
  device.dispose();
  settleApproval(false);
  if (session) session.controller.abort();
  channel.port.disconnect();
  $('pairing').value = '';
});
