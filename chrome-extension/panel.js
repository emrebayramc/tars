import { PanelChannel } from './channel.js';
import { parsePairing } from './protocol.js';
import { SharingSession, currentShareableTab } from './session.js';
import { ManagedSession } from './managed.js';
import { managedOrigins, hostPatterns } from './origins.js';

const $ = id => document.getElementById(id);
let session = null;
let approval = null;
let busy = false;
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
  if (session) void session.stop('Sharing ended: extension connection closed.');
  else { $('share').disabled = true; status('Extension connection closed. Reopen this panel.'); }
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
    $('allow-fills').checked = false;
    $('stop').hidden = true;
    $('stop').disabled = false;
    $('share').disabled = channel.closed;
    status(reason);
  },
};

$('pair-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (busy || session) return;
  busy = true;
  $('share').disabled = true;
  try {
    const pairing = parsePairing($('pairing').value);
    $('pairing').value = '';
    if ($('managed-mode').checked) {
      const origins = managedOrigins($('origins').value);
      const allowFills = $('allow-fills').checked;
      // Call directly during the submit gesture, before any asynchronous work.
      const granted = await chrome.permissions.request({ origins: hostPatterns(origins) });
      if (!granted) throw new Error('Approved site permissions were not granted.');
      const window = await chrome.windows.getCurrent();
      if (!Number.isInteger(window.id) || window.incognito || window.type !== 'normal') {
        throw new Error('Use a normal, non-incognito Chrome window.');
      }
      session = new ManagedSession(window.id, origins, allowFills, pairing, channel, view);
    } else {
      const tab = await currentShareableTab();
      session = new SharingSession(tab, pairing, channel, view);
    }
    pairing.code = null;
    $('pair-form').hidden = true;
    $('stop').hidden = false;
    $('site').textContent = session.managed ? session.origins.join('\n') : session.origin;
    status('Pairing with your local server…');
    await session.start();
  } catch (error) {
    $('pairing').value = '';
    if (session) await session.stop(error.message);
    else {
      busy = false;
      $('share').disabled = channel.closed;
      status(error.message || 'Could not start sharing.');
    }
  }
});
$('managed-mode').addEventListener('change', () => {
  const managed = $('managed-mode').checked;
  $('managed-options').hidden = !managed;
  $('origins').required = managed;
  $('share').textContent = managed ? 'Connect approved sites' : 'Share this tab';
});
$('stop').addEventListener('click', () => { if (session) void session.stop(); });
$('allow').addEventListener('click', () => settleApproval(true));
$('decline').addEventListener('click', () => settleApproval(false));
window.addEventListener('pagehide', () => {
  settleApproval(false);
  if (session) { session.controller.abort(); channel.port.disconnect(); }
  $('pairing').value = '';
});
