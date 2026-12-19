import { ChatClient } from './chat.js';

const $ = id => document.getElementById(id);
const status = text => { $('status').textContent = String(text || ''); };
const report = promise => { void promise.catch(error => status(error.message)); };
let snapshot = null;
let connected = true;
let online = false;
let sequence = 0;
let approval = null;
let approvalTimer = null;
let commentaryId = null;
let commentaryNode = null;
let loggedIn = false;
let chatLoaded = false;
let loginError = '';
let loginCopyCommand = '';
let loginCopyTimer = null;
let loginCopyEpoch = 0;
const pending = new Map();
const port = chrome.runtime.connect({ name: 'tars-panel' });

function command(type, fields = {}) {
  if (!connected) return Promise.reject(new Error('Extension disconnected. Reopen this panel.'));
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error('Extension response timed out. Reopen to sync its state.'));
    }, 30000);
    pending.set(id, { resolve, reject, timer });
    port.postMessage({ id, type, ...fields });
  });
}

function scroll() {
  $('conversation').scrollTop = $('conversation').scrollHeight;
}

function message(role, text) {
  const node = document.createElement('div');
  node.className = `message ${role}`;
  node.textContent = String(text || '');
  $('messages').append(node);
  $('empty').hidden = true;
  scroll();
  return node;
}

function loginFixCommand() {
  const prefix = "This folder's Chrome extension ID isn't registered with the local TARS Mac host yet. Run: ";
  const fix = loginError.startsWith(prefix) ? loginError.slice(prefix.length) : '';
  const match = fix.match(/^python -m tars\.chrome_native\.install --extension-id [a-p]{32} --enable$/);
  return match?.[0] === fix ? fix : '';
}

function renderEmpty() {
  const empty = !$('messages').childElementCount;
  $('empty').hidden = !empty;
  $('connect').hidden = snapshot?.loggingIn === true;
  $('login-wait').hidden = snapshot?.loggingIn !== true;
  $('login-cancel').hidden = snapshot?.loggingIn !== true;
  const retryForget = !loggedIn && !snapshot?.loggingIn && snapshot?.device && snapshot?.forgetFailed;
  const error = retryForget ? 'Log out could not finish. Retry log out.' : loginError;
  $('login-error').textContent = error;
  $('login-error').title = error;
  $('login-error').hidden = !error;
  const fix = !loggedIn && !snapshot?.loggingIn && !retryForget ? loginFixCommand() : '';
  if (fix !== loginCopyCommand) {
    loginCopyEpoch++;
    clearTimeout(loginCopyTimer);
    $('login-copy-command').textContent = 'Copy command';
    $('login-copy-command').disabled = false;
    loginCopyCommand = fix;
  }
  $('login-copy-command').hidden = !fix;
  $('login-forget-retry').hidden = !retryForget;
  $('login-forget-retry').disabled = !connected || snapshot?.busy || snapshot?.forgetting;
  $('menu-connect').disabled = !connected || !snapshot || snapshot.busy || snapshot.device?.enabled === true;
  $('connect').disabled = !connected || !snapshot || snapshot.busy;
}

function renderComposer() {
  $('send').textContent = chat.busy ? '■' : '↑';
  $('send').title = chat.busy ? 'Stop turn' : 'Send message';
  $('send').setAttribute('aria-label', $('send').title);
  $('send').disabled = chat.busy ? false : !loggedIn || !online || !$('message').value.trim();
  $('new').disabled = chat.busy || !online;
  $('model').disabled = chat.busy || !online;
}

const chat = new ChatClient({
  backend(value) { $('backend').value = chat.manualOverride ? value : ''; $('backend').placeholder = value || 'Automatic discovery'; },
  online(value) { online = value; $('online').textContent = value ? 'Online' : 'Offline'; $('online').classList.toggle('on', value); renderComposer(); },
  models(models) {
    const selected = $('model').value;
    const defaultOption = document.createElement('option');
    defaultOption.value = '';
    defaultOption.textContent = 'Backend default';
    $('model').replaceChildren(defaultOption);
    for (const model of models) {
      const option = document.createElement('option');
      option.value = model;
      option.textContent = model;
      $('model').append(option);
    }
    if (models.includes(selected)) $('model').value = selected;
  },
  state(state) {
    // Blank chat deliberately keeps the explicit override selected for the next turn.
    if (Object.hasOwn(state, 'session_model') || state.session_id) {
      const model = state.session_model || '';
      $('model').value = Array.from($('model').options).some(option => option.value === model) ? model : '';
    }
    $('messages').replaceChildren();
    commentaryId = null;
    commentaryNode = null;
    for (const entry of state.history || []) {
      if (entry.role === 'user' || entry.role === 'assistant') message(entry.role, entry.content);
    }
    renderEmpty();
    if (state.turn_active) status('This session has a running turn. Refresh History before resubmitting.');
  },
  sessions(sessions) {
    $('sessions').replaceChildren();
    for (const session of sessions) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = session.title || session.id;
      button.addEventListener('click', () => report(chat.select(session.id, session.working_dir).then(() => closeDrawer('history-drawer'))));
      $('sessions').append(button);
    }
  },
  message,
  busy() { commentaryId = null; commentaryNode = null; renderComposer(); },
  progress(text) { $('progress').textContent = text; scroll(); },
  commentary(id, delta) {
    if (!delta) return;
    if (!commentaryNode || commentaryId !== id) {
      commentaryId = id;
      commentaryNode = message('assistant commentary', '');
    }
    commentaryNode.append(document.createTextNode(delta));
    scroll();
  },
  error(text) { message('error', text); status(text); },
});

function detail(name, value, className = '') {
  if (value === undefined || value === null || (value === '' && !className)) return;
  const dt = document.createElement('dt');
  const dd = document.createElement('dd');
  dt.textContent = name;
  dd.textContent = String(value);
  dd.className = className;
  $('details').append(dt, dd);
}

function renderApproval(next) {
  if (next?.id === approval?.id) return;
  clearInterval(approvalTimer);
  approval = next || null;
  $('approval').hidden = !approval;
  $('details').replaceChildren();
  if (!approval) return;
  detail('Action', approval.action);
  detail('Target', String(approval.target || '').slice(0, 80));
  if (approval.action === 'browser_type') detail('Value', approval.value, 'approval-value');
  detail('Origin', approval.origin);
  detail('Destination', approval.destination);
  if (typeof approval.press_enter === 'boolean') detail('Enter', approval.press_enter ? 'Press Enter' : 'Do not press Enter');
  const parsed = typeof approval.expiresAt === 'number' ? approval.expiresAt : Date.parse(approval.expiresAt);
  const expires = Math.min(Date.now() + 25000, Number.isFinite(parsed) ? parsed : Date.now());
  const tick = () => {
    const seconds = Math.max(0, Math.ceil((expires - Date.now()) / 1000));
    $('countdown').textContent = `${seconds}s`;
    $('allow').disabled = seconds === 0;
    if (!seconds) {
      clearInterval(approvalTimer);
      const id = approval?.id;
      approval = null;
      $('approval').hidden = true;
      $('details').replaceChildren();
      if (id) report(command('approval-decision', { approvalId: id, allow: false }));
    }
  };
  $('decline').focus();
  tick();
  if (approval) approvalTimer = setInterval(tick, 200);
}

function renderSnapshot(state) {
  const finishedForget = snapshot?.forgetFailed && !state.forgetFailed && !state.device;
  snapshot = state;
  const wasLoggedIn = loggedIn;
  loggedIn = state.authorized === true && Boolean(state.device);
  $('login-view').hidden = loggedIn;
  $('chat-view').hidden = !loggedIn;
  if (!loggedIn) {
    if (wasLoggedIn) chat.reset();
    $('model').value = '';
    if (wasLoggedIn || finishedForget) loginError = '';
    $('history-drawer').hidden = true;
    $('menu-drawer').hidden = true;
  }
  if (chatLoaded && loggedIn) {
    const changed = chat.discover(state.backendUrl || '');
    if (!wasLoggedIn || changed) {
      loginError = '';
      if (!chat.busy) chat.blank();
      report(chat.refresh());
    }
  }
  $('badge').textContent = state.badge || 'OFF';
  $('badge').classList.toggle('on', state.badge === 'ON');
  $('site').textContent = state.origin || (state.device ? 'Device saved on this Mac' : 'No device connected');
  $('resume').disabled = !state.device || state.busy || state.device.enabled === true;
  $('stop').disabled = !(state.busy || state.device?.enabled || state.badge === 'ON');
  $('forget').disabled = !state.device || state.forgetting === true;
  $('share').disabled = state.busy;
  const auto = state.autoActions !== false;
  $('mode').textContent = auto ? 'Auto' : 'Ask';
  $('mode').setAttribute('aria-pressed', String(auto));
  $('menu-mode').checked = auto;
  $('mode').disabled = !state.device || state.busy;
  $('menu-mode').disabled = !state.device || state.busy;
  if (state.status) status(state.status);
  renderApproval(state.pendingApproval);
  renderEmpty();
  renderComposer();
}

port.onMessage.addListener(response => {
  if (response.type === 'state') { renderSnapshot(response); return; }
  const request = pending.get(response.id);
  if (!request) return;
  clearTimeout(request.timer);
  pending.delete(response.id);
  if (response.ok) request.resolve(response.text);
  else request.reject(new Error(response.text || 'Extension command failed.'));
});
port.onDisconnect.addListener(() => {
  connected = false;
  for (const request of pending.values()) {
    clearTimeout(request.timer);
    request.reject(new Error('Extension disconnected. Reopen this panel.'));
  }
  pending.clear();
  clearInterval(approvalTimer);
  approval = null;
  $('approval').hidden = true;
  $('details').replaceChildren();
  for (const id of ['connect', 'menu-connect', 'resume', 'stop', 'forget', 'login-forget-retry', 'share', 'mode', 'menu-mode']) $(id).disabled = true;
  status('Extension disconnected. Reopen this panel to sync.');
});

function connect(type = 'device-login') {
  const fail = error => {
    if (type !== 'device-login' || loggedIn) status(error.message);
    else { loginError = error.message; renderEmpty(); }
  };
  loginError = '';
  renderEmpty();
  // Request HTTPS permission directly inside the human gesture, before worker dispatch.
  try {
    const grant = chrome.permissions.request({ origins: ['https://*/*'] });
    void grant.then(allowed => {
      if (!allowed) throw new Error('HTTPS access was not granted.');
      return command(type, { autoActions: true });
    }).catch(fail);
  } catch (error) { fail(error); }
}
$('connect').addEventListener('click', () => connect());
$('menu-connect').addEventListener('click', () => connect('device-connect'));
$('login-cancel').addEventListener('click', () => report(command('device-login-cancel')));
$('login-forget-retry').addEventListener('click', () => report(command('device-logout')));
$('login-copy-command').addEventListener('click', async () => {
  const button = $('login-copy-command');
  const fix = loginFixCommand();
  if (button.hidden || !fix || fix !== loginCopyCommand) return;
  const epoch = ++loginCopyEpoch;
  clearTimeout(loginCopyTimer);
  button.disabled = true;
  try {
    await navigator.clipboard.writeText(fix);
    if (epoch === loginCopyEpoch) button.textContent = 'Copied';
  } catch {
    if (epoch === loginCopyEpoch) button.textContent = 'Copy failed';
  } finally {
    if (epoch === loginCopyEpoch) {
      button.disabled = false;
      loginCopyTimer = setTimeout(() => {
        if (epoch === loginCopyEpoch) button.textContent = 'Copy command';
      }, 1500);
    }
  }
});
for (const [id, type] of [['resume', 'device-resume'], ['stop', 'device-stop'], ['forget', 'device-logout']]) {
  $(id).addEventListener('click', () => report(command(type)));
}
$('mode').addEventListener('click', () => report(command('set-mode', { autoActions: snapshot?.autoActions === false })));
$('menu-mode').addEventListener('change', () => report(command('set-mode', { autoActions: $('menu-mode').checked })));
$('pair-form').addEventListener('submit', event => {
  event.preventDefault();
  const pairingCode = $('pairing').value;
  $('pairing').value = '';
  report(command('legacy-pair', { pairingCode }));
});
for (const [id, allow] of [['allow', true], ['decline', false]]) {
  $(id).addEventListener('click', () => {
    if (!approval) return;
    const approvalId = approval.id;
    clearInterval(approvalTimer);
    approval = null;
    $('approval').hidden = true;
    $('details').replaceChildren();
    report(command('approval-decision', { approvalId, allow }));
  });
}

function grow() {
  $('message').style.height = 'auto';
  $('message').style.height = `${Math.min(180, $('message').scrollHeight)}px`;
  renderComposer();
}
$('message').addEventListener('input', grow);
$('message').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!chat.busy && !$('send').disabled) $('composer').requestSubmit();
  }
});
$('composer').addEventListener('submit', event => {
  event.preventDefault();
  if (chat.busy) { report(chat.cancelTurn()); return; }
  const text = $('message').value.trim();
  if (!text || !online) return;
  $('message').value = '';
  grow();
  report(chat.sendTurn(text, $('model').value));
});
$('new').addEventListener('click', () => { chat.blank(); $('message').focus(); });
$('model').addEventListener('change', () => {
  if ($('model').value) report(chat.changeModel($('model').value));
  else chat.blank();
});
$('backend-form').addEventListener('submit', event => { event.preventDefault();
  if (chat.busy) { status('Wait for the current turn before changing backend.'); return; }
  chat.apiKey = $('api-key').value;
  report(chat.saveBackend($('backend').value)); });
$('refresh').addEventListener('click', () => report(chat.refresh()));
$('history-refresh').addEventListener('click', () => {
  if (chat.busy) { status('Wait for the current stream before refreshing History.'); return; }
  report(chat.listHistory());
});
function closeDrawer(id) {
  $(id).hidden = true;
  $(id === 'history-drawer' ? 'history-open' : 'menu-open').focus();
}
for (const id of ['history', 'menu']) {
  $(`${id}-open`).addEventListener('click', () => {
    $('history-drawer').hidden = true;
    $('menu-drawer').hidden = true;
    $(`${id}-drawer`).hidden = false;
    $(`${id}-drawer`).querySelector('button').focus();
    if (id === 'history' && !chat.busy) report(chat.listHistory());
  });
}
for (const button of document.querySelectorAll('[data-close]')) button.addEventListener('click', () => closeDrawer(button.dataset.close));
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  for (const id of ['history-drawer', 'menu-drawer']) if (!$(id).hidden) closeDrawer(id);
});
// No pagehide teardown: the worker, not the panel, owns devices and live sharing.
report(command('sync'));
report(chat.load().then(() => {
  chatLoaded = true;
  if (snapshot) {
    chat.discover(snapshot.backendUrl || '');
    if (loggedIn) report(chat.refresh());
  }
}));
