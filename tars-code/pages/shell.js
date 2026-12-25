const { send, startSession, onEvent } = window.tarsShell;
const $ = id => document.getElementById(id);
const make = (tag, properties = {}, ...children) => {
  const element = Object.assign(document.createElement(tag), properties);
  element.append(...children);
  return element;
};

// Layout

const WIDTH_KEY = 'sidebarWidth';
const setWidth = width => {
  const next = Math.min(440, Math.max(210, width));
  document.body.style.setProperty('--sidebar-width', `${next}px`);
  localStorage.setItem(WIDTH_KEY, next);
};
setWidth(Number(localStorage.getItem(WIDTH_KEY)) || 272);
document.body.classList.toggle('mac', navigator.platform.startsWith('Mac'));
const { classList } = document.body;
/** The chat stays readable next to only one of the sidebar and the side panel in a narrow window. */
const isCramped = () => innerWidth < 1080 && classList.contains('panel') && !classList.contains('no-sidebar');
const toggleSidebar = () => {
  classList.toggle('no-sidebar');
  if (isCramped()) $('togglePanel').click();
};
$('toggleSidebar').addEventListener('click', toggleSidebar);
function dragToResize(resizer, move) {
  resizer.addEventListener('pointerdown', event => {
    resizer.setPointerCapture(event.pointerId);
    document.body.classList.add('resizing');
    resizer.addEventListener('pointermove', move);
    resizer.addEventListener('lostpointercapture', () => {
      resizer.removeEventListener('pointermove', move);
      document.body.classList.remove('resizing');
    }, { once: true });
  });
}
dragToResize($('resizer'), event => setWidth(event.clientX));

// Pages

const frames = new Map();
let shown;

function render({ active, home, pages }) {
  const ids = new Set(pages.map(page => page.id));
  for (const [id, frame] of frames) {
    if (ids.has(id)) continue;
    frame.remove();
    frames.delete(id);
  }
  for (const { id, kind, title } of pages) {
    if (!frames.has(id)) {
      const frame = make('iframe', { src: `tars://page/view/${id}` });
      frames.set(id, frame);
      ({ sidebar: $('sidebar'), tasks: $('tasksTab') }[kind] ?? document.querySelector('main')).append(frame);
    }
    const frame = frames.get(id);
    frame.title = title;
    if (kind === 'chat' || kind === 'other') frame.hidden = id !== active;
  }

  const page = pages.find(candidate => candidate.id === active);
  const isChat = page?.kind === 'chat';
  $('home').hidden = !!page;
  $('sessionMenu').hidden = !isChat;
  $('sessionMenu').firstElementChild.textContent = isChat ? page.title : '';
  $('pageTitle').hidden = $('closePage').hidden = !page || isChat;
  $('pageTitle').textContent = page?.title ?? '';
  document.title = page ? `${page.title} · TARS` : 'TARS';

  $('repository').textContent = home.repository ?? 'Choose a repository';
  $('model').textContent = home.model?.split('/').pop() ?? 'Choose a model';
  $('model').title = home.model ?? '';
  $('backend').textContent = home.backend.label;
  $('backend').className = `chip ${home.backend.online === undefined ? '' : home.backend.online ? 'online' : 'offline'}`;
  $('offline').hidden = home.backend.online !== false;
  $('offline').firstElementChild.textContent = home.backend.problem ?? 'TARS can’t reach its backend.';
  $('offline').querySelector('[data-action="start-backend"]').hidden = !home.backend.canStart;

  if (shown === active && shown !== undefined) return;
  const first = shown === undefined && !page && document.activeElement !== document.body;
  shown = active;
  if (!first) focusMessage();
}

function focusMessage() {
  if (shown) {
    frames.get(shown)?.focus();
    send('focus-message');
  } else if (!$('dialog').open) $('message').focus();
}

$('sessionMenu').addEventListener('click', () => send('session-menu'));
$('closePage').addEventListener('click', () => send('close-page'));
for (const button of document.querySelectorAll('[data-action]')) {
  button.addEventListener('click', event => {
    event.preventDefault();
    send(button.dataset.action);
  });
}

// "What's next?"

let files = [];
let starting = false;

function renderComposer() {
  $('message').readOnly = $('attach').disabled = starting;
  $('submit').disabled = starting || !($('message').value.trim() || files.length);
  $('attachments').replaceChildren(...files.map(file => {
    const button = make('button', { type: 'button', textContent: file.name, title: `Remove ${file.name}` });
    button.addEventListener('click', () => { files = files.filter(other => other !== file); send('draft', { files }); renderComposer(); });
    return button;
  }));
}

/** Browsers report no type, or a spreadsheet type, for some of these. */
function mimeType(file) {
  const name = file.name.toLowerCase();
  if (name.endsWith('.csv')) return 'text/csv';
  if (name.endsWith('.pdf')) return 'application/pdf';
  return file.type;
}

async function attach(list) {
  if (starting) return;
  for (const file of list) {
    const mime = mimeType(file);
    if (!mime.startsWith('image/') && mime !== 'application/pdf' && mime !== 'text/csv') {
      notice({ level: 'warn', message: `TARS can’t attach ${file.name}. Use an image, PDF, or CSV.`, actions: [] });
      continue;
    }
    if (mime === 'text/csv' && file.size > 10 * 1024 * 1024) {
      notice({ level: 'warn', message: `${file.name} exceeds the 10 MB CSV limit.`, actions: [] });
      continue;
    }
    const url = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
    files.push({ name: file.name, mime, data: url.split(',')[1] });
  }
  send('draft', { files });
  renderComposer();
}

$('message').addEventListener('input', () => {
  send('draft', { text: $('message').value });
  renderComposer();
});
$('message').addEventListener('keydown', event => {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  $('composer').requestSubmit($('submit'));
});
$('message').addEventListener('paste', event => {
  if (!event.clipboardData.files.length) return;
  event.preventDefault();
  void attach(event.clipboardData.files);
});
$('home').addEventListener('dragover', event => {
  if (event.dataTransfer.types.includes('Files')) event.preventDefault();
});
$('home').addEventListener('drop', event => {
  if (!event.dataTransfer.files.length) return;
  event.preventDefault();
  void attach([...event.dataTransfer.files]);
});
$('attach').addEventListener('click', () => $('files').click());
$('files').addEventListener('change', () => { void attach([...$('files').files]); $('files').value = ''; });
$('composer').addEventListener('submit', async event => {
  event.preventDefault();
  if ($('submit').disabled) return;
  starting = true;
  renderComposer();
  // Keep the text until the session exists, so a failure loses nothing.
  const started = await startSession({ text: $('message').value.trim(), files });
  starting = false;
  if (started) {
    $('message').value = '';
    files = [];
  }
  renderComposer();
});

// Notices and dialogs

const answer = (id, value) => send('answer', { id, value });
const waiting = [];
let current;

function notice({ id, level, message, actions }) {
  const box = make('div', { className: `notice ${level}` }, make('p', { textContent: message }));
  const finish = value => {
    if (!box.isConnected) return;
    box.remove();
    if (id) answer(id, value);
  };
  const close = make('button', { className: 'icon', title: 'Dismiss', ariaLabel: 'Dismiss', textContent: '✕' });
  close.addEventListener('click', () => finish());
  box.append(close);
  if (actions.length) {
    box.append(make('div', { className: 'actions' }, ...actions.map(action => {
      const button = make('button', { textContent: action });
      button.addEventListener('click', () => finish(action));
      return button;
    })));
  } else {
    setTimeout(finish, level === 'info' ? 6000 : 15000);
  }
  $('notices').append(box);
}

function next() {
  if (current || !waiting.length) return;
  current = waiting.shift();
  const { id, kind } = current;
  const dialog = $('dialog');
  dialog.className = kind;
  dialog.replaceChildren({ modal, input, pick }[kind](current, value => answer(id, value)));
  dialog.returnValue = '';
  dialog.showModal();
}

/** Typed answers wait for the app to accept them; it sends "withdraw" then, or "invalid". */
function finish(id) {
  if (current?.id !== id) {
    const index = waiting.findIndex(question => question.id === id);
    if (index >= 0) waiting.splice(index, 1);
    return;
  }
  current = undefined;
  $('dialog').close();
  next();
  if (!current) focusMessage();
}

$('dialog').addEventListener('cancel', event => {
  event.preventDefault();
  const { id } = current;
  answer(id);
  finish(id);
});

function modal({ id, message, detail, actions }, reply) {
  const choose = (label, value) => {
    const button = make('button', { type: 'button', textContent: label });
    button.addEventListener('click', () => { reply(value); finish(id); });
    return button;
  };
  // The first action is the main one. It sits last, where the eye ends.
  const choices = actions.map(action => choose(action, action)).reverse();
  const primary = choices.at(-1) ?? choose('OK');
  primary.classList.add('primary');
  // A question can open while the user types, so no key may answer it by accident.
  primary.autofocus = !actions.length;
  return make('form', { tabIndex: -1, autofocus: actions.length > 0 },
    make('h3', { textContent: message }),
    ...detail ? [make('p', { textContent: detail })] : [],
    make('div', { className: 'actions' }, ...actions.length ? [choose('Cancel')] : [], ...choices.length ? choices : [primary]));
}

function input({ id, title, prompt, value, placeHolder, password }, reply) {
  const field = make('input', {
    type: password ? 'password' : 'text', value: value ?? '', placeholder: placeHolder ?? '', autofocus: true, ariaLabel: title,
  });
  const cancel = make('button', { type: 'button', textContent: 'Cancel' });
  cancel.addEventListener('click', () => { reply(); finish(id); });
  const form = make('form', {},
    make('h3', { textContent: title }),
    ...prompt ? [make('p', { textContent: prompt })] : [],
    field,
    make('p', { className: 'problem', hidden: true }),
    make('div', { className: 'actions' }, cancel, make('button', { className: 'primary', textContent: 'Continue' })));
  form.addEventListener('submit', event => { event.preventDefault(); reply(field.value); });
  setTimeout(() => field.select());
  return form;
}

/** A repository can have more files than a page can draw. */
const MAX_SHOWN_OPTIONS = 300;

function pick({ id, title, placeHolder, matchOnDescription, items }, reply) {
  const search = make('input', { placeholder: placeHolder ?? 'Search', autofocus: true, ariaLabel: title });
  const list = make('div', { className: 'options' });
  let matches = [];
  let total = 0;
  let selected = 0;
  const choose = index => { reply(index); finish(id); };
  const draw = () => {
    const more = total - matches.length;
    list.replaceChildren(...matches.map(({ item, index }, position) => {
      const button = make('button', { type: 'button', className: `option${position === selected ? ' current' : ''}` },
        make('span', { textContent: item.label }), make('small', { textContent: item.description ?? '', title: item.description ?? '' }));
      button.addEventListener('click', () => choose(index));
      button.addEventListener('pointermove', () => {
        if (selected === position) return;
        list.children[selected]?.classList.remove('current');
        selected = position;
        button.classList.add('current');
      });
      return button;
    }), ...more ? [make('p', { textContent: `${more} more. Type to narrow the list.` })] : []);
  };
  const filter = () => {
    const query = search.value.trim().toLowerCase();
    matches = items.map((item, index) => ({ item, index })).filter(({ item }) =>
      item.label.toLowerCase().includes(query) || (matchOnDescription && item.description?.toLowerCase().includes(query)));
    total = matches.length;
    matches = matches.slice(0, MAX_SHOWN_OPTIONS);
    selected = 0;
    draw();
  };
  search.addEventListener('input', filter);
  search.addEventListener('keydown', event => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    if (!matches.length) return;
    selected = (selected + (event.key === 'ArrowDown' ? 1 : matches.length - 1)) % matches.length;
    draw();
    list.children[selected].scrollIntoView({ block: 'nearest' });
  });
  const form = make('form', {}, make('h3', { textContent: title }), search, list);
  form.addEventListener('submit', event => { event.preventDefault(); if (matches[selected]) choose(matches[selected].index); });
  filter();
  return form;
}

onEvent((name, value) => {
  if (name === 'state') render(value);
  else if (name === 'draft') {
    $('message').value = value.text ?? '';
    files = value.files ?? [];
    renderComposer();
  } else if (name === 'toggle-sidebar') toggleSidebar();
  else if (name === 'focus') focusMessage();
  else if (name === 'withdraw') finish(value);
  else if (name === 'invalid') {
    if (current?.id !== value.id) return;
    Object.assign(document.querySelector('dialog .problem'), { textContent: value.problem, hidden: false });
  } else if (name === 'ask') {
    if (value.kind === 'notice') notice(value);
    else {
      waiting.push(value);
      next();
    }
  }
});
renderComposer();
send('ready');
