// The panel on the right: changes, files, terminals, and the session's tasks.
(() => {
  const call = window.tarsShell.panel;
  const REFRESH_MS = 4000;
  const LINE_HEIGHT = 19;
  const MAX_SHOWN_MATCHES = 300;
  const TABS = ['changes', 'files', 'terminal', 'tasks'];

  let folder;
  let tab = localStorage.getItem('panelTab') ?? 'changes';
  const isOpen = () => document.body.classList.contains('panel');
  const problem = error => make('p', { className: 'empty', textContent: String(error?.message ?? error).replace(/^Error invoking remote method '[^']*': (Error: )?/, '') });
  const icon = path => {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 16 16');
    const line = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    line.setAttribute('d', path);
    svg.append(line);
    return svg;
  };

  // Layout

  const setPanelWidth = width => {
    const next = Math.min(innerWidth - 420, Math.max(320, width));
    document.body.style.setProperty('--panel-width', `${next}px`);
    localStorage.setItem('panelWidth', next);
  };
  setPanelWidth(Number(localStorage.getItem('panelWidth')) || 460);
  dragToResize($('panelResizer'), event => setPanelWidth(innerWidth - event.clientX));

  let tookSidebar = false;
  /** Hides the sidebar while the panel needs its space. */
  function makeRoom() {
    if (isCramped()) tookSidebar = true;
    else if (!tookSidebar || innerWidth < 1080 && isOpen()) return;
    else tookSidebar = false;
    document.body.classList.toggle('no-sidebar', tookSidebar);
  }
  addEventListener('resize', makeRoom);

  /** Only something the user did may move the keyboard to the terminal. */
  function open(next = tab, focus = true) {
    tab = TABS.includes(next) ? next : 'changes';
    localStorage.setItem('panelTab', tab);
    localStorage.setItem('panelOpen', '1');
    document.body.classList.add('panel');
    makeRoom();
    draw(focus);
  }

  function close() {
    localStorage.removeItem('panelOpen');
    document.body.classList.remove('panel');
    makeRoom();
    draw();
    focusMessage();
  }

  const toggle = next => isOpen() && (!next || next === tab) ? close() : open(next);

  function draw(focus = false) {
    $('togglePanel').ariaExpanded = String(isOpen());
    for (const name of TABS) {
      const shown = isOpen() && name === tab;
      $(`${name}Tab`).hidden = !shown;
      document.querySelector(`[data-tab="${name}"]`).ariaSelected = String(name === tab);
    }
    clearTimeout(refreshTimer);
    if (!isOpen()) return;
    if (tab === 'changes') void refreshChanges();
    if (tab === 'files') void ($('fileView').childElementCount ? refreshFile() : refreshFiles());
    if (tab === 'terminal') void showTerminals(focus);
  }

  $('togglePanel').addEventListener('click', () => toggle());
  for (const button of document.querySelectorAll('[data-tab]')) button.addEventListener('click', () => open(button.dataset.tab));

  /** Redraws a list, keeping its scroll position and the focused item. */
  function redraw(list, draw) {
    const { scrollTop } = list;
    const focused = list.contains(document.activeElement) ? document.activeElement.dataset.key : undefined;
    draw();
    list.scrollTop = scrollTop;
    if (focused) [...list.querySelectorAll('[data-key]')].find(item => item.dataset.key === focused)?.focus({ preventScroll: true });
  }

  function keyed(key, item) {
    item.dataset.key = key;
    return item;
  }

  // Changes

  let scope = localStorage.getItem('changeScope') ?? 'work';
  let refreshTimer;
  let refreshing;
  const expanded = new Map();

  function diffRows(diff) {
    const rows = [];
    let before = 0;
    let after = 0;
    let inHunk = false;
    for (const line of diff.split('\n')) {
      // A file replaced by a link has two parts.
      if (line.startsWith('diff --git ')) inHunk = false;
      const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
      if (hunk) {
        if (inHunk) rows.push(make('div', { className: 'gap', textContent: '⋯' }));
        [before, after, inHunk] = [Number(hunk[1]), Number(hunk[2]), true];
        continue;
      }
      if (!inHunk) {
        if (line.startsWith('Binary files')) rows.push(make('div', { className: 'gap', textContent: 'Binary file' }));
        continue;
      }
      const kind = { '+': 'plus', '-': 'minus', ' ': 'same' }[line[0]];
      if (!kind) continue;
      const number = kind === 'minus' ? before : after;
      if (kind !== 'plus') before += 1;
      if (kind !== 'minus') after += 1;
      rows.push(make('div', { className: kind }, make('span', { textContent: number }), make('code', { textContent: line.slice(1) || ' ' })));
    }
    return rows.length ? rows : [make('div', { className: 'gap', textContent: 'No text changes' })];
  }

  async function loadDiff(file, box) {
    const path = file.path;
    try {
      const diff = await call('diff', scope, file);
      if (box.dataset.diff === diff) return;
      box.dataset.diff = diff;
      box.replaceChildren(...diffRows(diff));
    } catch (error) {
      box.replaceChildren(problem(error));
    }
    if (expanded.has(path)) expanded.set(path, box);
  }

  function changedFile(file) {
    const split = file.path.lastIndexOf('/') + 1;
    const counts = file.state === 'untracked' ? [make('em', { textContent: 'New' })] : [
      ...file.added ? [make('ins', { textContent: `+${file.added}` })] : [],
      ...file.deleted ? [make('del', { textContent: `−${file.deleted}` })] : [],
      ...file.state === 'deleted' ? [make('em', { textContent: 'Deleted' })] : [],
    ];
    const head = make('button', { className: 'changed', title: file.path, ariaExpanded: String(expanded.has(file.path)) },
      make('span', {}, make('b', { textContent: file.path.slice(split) }), make('small', { textContent: file.path.slice(0, split) })), ...counts);
    const row = make('div', { className: 'change' }, keyed(file.path, head));
    if (file.state !== 'deleted') {
      const edit = make('button', { className: 'icon', title: 'Open in my editor', ariaLabel: `Open ${file.path} in my editor` }, icon('M9.500 3H13v3.500M13 3 7.500 8.500M11 9.500V13H3V5h3.500'));
      edit.addEventListener('click', () => { call('edit', file.path).catch(showProblem); });
      row.append(keyed(`edit ${file.path}`, edit));
    }
    head.addEventListener('click', () => {
      if (expanded.delete(file.path)) row.querySelector('.diff').remove();
      else {
        const box = make('div', { className: 'diff' });
        expanded.set(file.path, box);
        row.append(box);
        void loadDiff(file, box);
      }
      head.ariaExpanded = String(expanded.has(file.path));
    });
    const box = expanded.get(file.path);
    if (box) {
      row.append(box);
      void loadDiff(file, box);
    }
    return row;
  }

  let drawnChanges;
  async function refreshChanges() {
    clearTimeout(refreshTimer);
    const request = refreshing = {};
    try {
      const changes = folder && await call('changes', scope);
      if (request !== refreshing) return;
      const key = JSON.stringify([folder, scope, changes]);
      if (key === drawnChanges) {
        for (const file of changes?.files ?? []) if (expanded.has(file.path)) void loadDiff(file, expanded.get(file.path));
      } else drawChanges(changes);
      drawnChanges = key;
    } catch (error) {
      if (request !== refreshing) return;
      drawnChanges = undefined;
      $('changeList').replaceChildren(problem(error));
    }
    if (isOpen() && tab === 'changes') refreshTimer = setTimeout(refreshChanges, REFRESH_MS);
  }

  function drawChanges(changes) {
    const against = changes?.against?.replace(/^origin\//, '');
    $('changeScope').hidden = !against;
    for (const button of $('changeScope').children) button.ariaPressed = String(button.value === scope);
    $('changeScope').lastElementChild.textContent = `Since ${against}`;
    const files = changes?.files ?? [];
    const total = name => files.reduce((sum, file) => sum + (file[name] ?? 0), 0);
    $('changeTotal').textContent = files.length ? `${files.length} ${files.length === 1 ? 'file' : 'files'}  +${total('added')} −${total('deleted')}` : '';
    const empty = !folder ? 'Choose a repository to see its changes.'
      : !changes ? 'This folder isn’t a Git repository.'
        : scope === 'work' ? 'No uncommitted changes.' : `No changes since ${against}.`;
    redraw($('changeList'), () => $('changeList').replaceChildren(...files.length ? files.map(changedFile) : [make('p', { className: 'empty', textContent: empty })]));
  }

  for (const button of $('changeScope').children) {
    button.addEventListener('click', () => {
      scope = button.value;
      localStorage.setItem('changeScope', scope);
      void refreshChanges();
    });
  }

  const showProblem = error => notice({ level: 'error', message: problem(error).textContent, actions: [] });

  // Files

  let paths = [];
  /** The folder that the list shows. */
  let listed;
  const openFolders = new Set();
  /** The open file. */
  let viewed;

  async function refreshFiles() {
    clearTimeout(refreshTimer);
    const wanted = folder;
    const started = Date.now();
    try {
      const found = wanted ? await call('files') : [];
      if (wanted !== folder) return;
      if (listed !== (wanted ?? '') || found.join('\0') !== paths.join('\0')) {
        paths = found;
        listed = wanted ?? '';
        redraw($('fileList'), drawFiles);
      }
    } catch (error) {
      if (wanted !== folder) return;
      listed = undefined;
      $('fileList').replaceChildren(problem(error));
    }
    // Listing a very large repository takes long, so do it less often.
    if (isOpen() && tab === 'files' && !viewed) refreshTimer = setTimeout(refreshFiles, Math.max(REFRESH_MS, 10 * (Date.now() - started)));
  }

  const fileButton = (path, label) => {
    const button = make('button', { className: 'file', title: path, textContent: label });
    button.addEventListener('click', () => { call('view', path).catch(showProblem); });
    return keyed(path, button);
  };

  /** One folder's entries. Subfolders are drawn when they open. */
  function entries(list, prefix) {
    const folders = new Map();
    const files = [];
    for (const path of list) {
      const rest = path.slice(prefix.length);
      const slash = rest.indexOf('/');
      if (slash < 0) files.push(fileButton(path, rest));
      else {
        const name = rest.slice(0, slash);
        if (!folders.has(name)) folders.set(name, []);
        folders.get(name).push(path);
      }
    }
    return [...[...folders].map(([name, inside]) => {
      const path = `${prefix}${name}/`;
      const details = make('details', { open: openFolders.has(path) }, keyed(path, make('summary', { textContent: name })));
      const fill = () => { if (details.childElementCount === 1) details.append(...entries(inside, path)); };
      if (details.open) fill();
      details.addEventListener('toggle', () => {
        if (!details.open) openFolders.delete(path);
        else {
          openFolders.add(path);
          fill();
        }
      });
      return details;
    }), ...files];
  }

  function drawFiles() {
    const query = $('fileFilter').value.trim().toLowerCase();
    if (!query) {
      $('fileList').replaceChildren(...paths.length ? entries(paths, '') : [make('p', {
        className: 'empty', textContent: folder ? 'This repository has no files.' : 'Choose a repository to see its files.',
      })]);
      return;
    }
    const matches = paths.filter(path => path.toLowerCase().includes(query));
    $('fileList').replaceChildren(...matches.slice(0, MAX_SHOWN_MATCHES).map(path => fileButton(path, path)),
      ...matches.length > MAX_SHOWN_MATCHES ? [make('p', { className: 'empty', textContent: `${matches.length - MAX_SHOWN_MATCHES} more. Type more to narrow the list.` })] : [],
      ...matches.length ? [] : [make('p', { className: 'empty', textContent: 'No matching files.' })]);
  }

  function closeFile() {
    viewed = undefined;
    clearTimeout(refreshTimer);
    $('fileView').replaceChildren();
    $('fileBrowser').hidden = false;
    void refreshFiles();
  }

  function viewFile(file) {
    viewed = file;
    drawFile(file);
    open('files');
  }

  async function refreshFile() {
    clearTimeout(refreshTimer);
    const file = viewed;
    if (!file) return;
    try {
      const { path, ...found } = await call('reread') ?? {};
      if (file !== viewed) return;
      if (path === file.path) {
        const { scrollTop, scrollLeft } = $('fileView').lastElementChild;
        drawFile({ path, name: file.name, ...found });
        $('fileView').lastElementChild.scrollTo(scrollLeft, scrollTop);
      }
    } catch (error) {
      showProblem(error);
      return;
    }
    if (isOpen() && tab === 'files' && $('fileView').childElementCount) refreshTimer = setTimeout(refreshFile, REFRESH_MS);
  }

  function drawFile({ path, name, line, text, image, note }) {
    $('fileBrowser').hidden = true;
    const back = make('button', { className: 'icon', title: 'All files', ariaLabel: 'All files' }, icon('M9.500 3.500 5 8l4.500 4.500'));
    back.addEventListener('click', () => {
      closeFile();
      [...$('fileList').querySelectorAll('.file')].find(item => item.title === path)?.focus();
    });
    const edit = make('button', { className: 'small', textContent: 'Open in my editor' });
    edit.addEventListener('click', () => { call('edit', path, line).catch(showProblem); });
    const body = make('div', { className: 'fileBody' });
    if (text === undefined) body.append(image ? make('img', { src: image, alt: name }) : make('p', { className: 'empty', textContent: note }));
    else {
      const count = text.split('\n').length;
      const code = make('pre', { textContent: text });
      const numbers = make('pre', { className: 'numbers', textContent: Array.from({ length: count }, (_, index) => index + 1).join('\n') });
      body.append(numbers, code);
      if (line) {
        const mark = make('div', { className: 'mark' });
        mark.style.top = `${(line - 1) * LINE_HEIGHT}px`;
        body.prepend(mark);
      }
    }
    $('fileView').replaceChildren(make('div', { className: 'fileHead' }, back, make('span', { textContent: name, title: path }), edit), body);
    if (line) body.scrollTop = Math.max(0, (line - 6) * LINE_HEIGHT);
  }

  $('fileFilter').addEventListener('input', drawFiles);

  // Terminal

  const screens = new Map();
  let terminals = [];
  let currentTerminal;
  /** The user closed a terminal, so the keyboard goes to the one that takes its place. */
  let closing = false;
  const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const colors = () => ({
    background: css('--bg'), foreground: css('--text'), cursor: css('--text'), cursorAccent: css('--bg'),
    selectionBackground: css('--border-strong'), blue: css('--running'), green: css('--good'), yellow: css('--warn'), red: css('--bad'),
  });

  function screenFor(id) {
    if (screens.has(id)) return screens.get(id);
    const element = make('div', { className: 'screen' });
    $('screens').append(element);
    const view = new Terminal({ fontFamily: css('--mono'), fontSize: 12, theme: colors(), scrollback: 5000, macOptionIsMeta: true });
    const fit = new FitAddon.FitAddon();
    view.loadAddon(fit);
    view.open(element);
    const screen = { element, view, fit, seen: Infinity, early: [] };
    screens.set(id, screen);
    view.onData(data => call('terminal-input', id, data));
    view.onResize(({ cols, rows }) => call('terminal-resize', id, cols, rows));
    void call('terminal-read', id).then(({ output, written, readOnly }) => {
      view.options.disableStdin = readOnly;
      view.options.cursorInactiveStyle = readOnly ? 'none' : 'outline';
      view.write(output);
      screen.seen = written;
      for (const late of screen.early.filter(event => event.written > written)) receive(late);
      screen.early = [];
    });
    return screen;
  }

  function receive(event) {
    const screen = screens.get(event.id);
    if (!screen) return;
    if (screen.seen === Infinity) screen.early.push(event);
    else {
      screen.seen = event.written;
      screen.view.write(event.data);
    }
  }

  const visibleTerminals = () => terminals.filter(terminal => !terminal.folder || terminal.folder === folder);

  async function showTerminals(focus) {
    terminals = await call('terminals');
    if (!visibleTerminals().some(terminal => terminal.folder) && folder) await newTerminal(focus);
    else drawTerminals(focus);
  }

  async function newTerminal(focus) {
    try {
      currentTerminal = await call('terminal-open');
      terminals = await call('terminals');
      drawTerminals(focus);
    } catch (error) {
      showProblem(error);
    }
  }

  function drawTerminals(focus = false) {
    for (const [id, screen] of screens) {
      if (terminals.some(terminal => terminal.id === id)) continue;
      screen.view.dispose();
      screen.element.remove();
      screens.delete(id);
    }
    const shown = visibleTerminals();
    if (!shown.some(terminal => terminal.id === currentTerminal)) {
      currentTerminal = (shown.findLast(terminal => terminal.folder) ?? shown.at(-1))?.id;
    }
    $('terminalList').replaceChildren(...shown.map(({ id, title, folder: owner }) => {
      const select = make('button', { textContent: title, ariaPressed: String(id === currentTerminal) });
      select.addEventListener('click', () => { currentTerminal = id; drawTerminals(true); });
      if (!owner) return select;
      const end = make('button', { className: 'end', title: `Close ${title}`, ariaLabel: `Close ${title}`, textContent: '✕' });
      end.addEventListener('click', () => { closing = true; void call('terminal-close', id); });
      return make('span', {}, select, end);
    }));
    if (!isOpen() || tab !== 'terminal' || !currentTerminal) return;
    $('terminalList').querySelector('[aria-pressed="true"]').scrollIntoView({ block: 'nearest', inline: 'nearest' });
    const current = screenFor(currentTerminal);
    for (const screen of screens.values()) screen.element.hidden = screen !== current;
    current.fit.fit();
    if (focus) current.view.focus();
  }

  $('newTerminal').addEventListener('click', () => newTerminal(true));
  new ResizeObserver(() => {
    if (isOpen() && tab === 'terminal') screens.get(currentTerminal)?.fit.fit();
  }).observe($('screens'));
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    for (const { view } of screens.values()) view.options.theme = colors();
  });

  onEvent((name, value) => {
    if (name === 'state') {
      if (value.folder === folder) return;
      folder = value.folder;
      expanded.clear();
      paths = [];
      listed = undefined;
      openFolders.clear();
      if ($('fileView').childElementCount) closeFile();
      draw();
    } else if (name === 'show-panel') open(value);
    else if (name === 'toggle-panel') toggle(value);
    else if (name === 'view-file') viewFile(value);
    else if (name === 'terminal-output') receive(value);
    else if (name === 'terminals') {
      terminals = value;
      if (isOpen() && tab === 'terminal') drawTerminals(closing);
      closing = false;
    }
  });
  if (localStorage.getItem('panelOpen')) open(tab, false);
  else draw();
})();
