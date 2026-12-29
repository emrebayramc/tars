const tarsApi = acquireTarsApi();
window.TARS_WEBVIEW_API = tarsApi;
const log = document.getElementById('log');
const inp = document.getElementById('input');
const snd = document.getElementById('send');
const banner = document.getElementById('banner');
const thumbs = document.getElementById('thumbs');
const fileInput = document.getElementById('fileInput');
const bar = document.getElementById('bar');
const newChatBtn = document.getElementById('newChatBtn');
const sessionSelect = document.getElementById('sessionSelect');
const exportBtn = document.getElementById('exportBtn');
const importBtn = document.getElementById('importBtn');
const deleteBtn = document.getElementById('deleteBtn');
const logsBtn = document.getElementById('logsBtn');

const renameBtn = document.getElementById('renameBtn');
const sessionIdBar = document.getElementById('sessionIdBar');
const sessionIdText = document.getElementById('sessionIdText');
const sessionIdCopyBtn = document.getElementById('sessionIdCopyBtn');
const modePicker = document.getElementById('modePicker');
var statusWidgets = window.TARS_STATUS_WIDGETS || {};
var MODE_STORAGE_KEY = 'tarsChatMode.v1';
var VALID_MODES = Array.isArray(window.TARS_CHAT_MODES) ? window.TARS_CHAT_MODES : ['auto', 'execute', 'plan', 'investigate', 'video'];

function loadStoredMode() {
  try {
    return 'auto';
  } catch (_) { return 'auto'; }
}

function persistMode(mode) {
  mode = 'auto';
  try { localStorage.setItem(MODE_STORAGE_KEY, mode); } catch (_) { /* webview may block */ }
  try {
    var s = tarsApi.getState() || {};
    s.mode = mode;
    tarsApi.setState(s);
  } catch (_) { /* fine */ }
}

function currentMode() {
  return 'auto';
}

function setMode(mode) {
  mode = 'auto';
  if (modePicker) {
    modePicker.value = mode;
    modePicker.setAttribute('data-mode', mode);
  }
  persistMode(mode);
}

if (modePicker) {
  var initialMode = loadStoredMode();
  setMode(initialMode);
  modePicker.addEventListener('change', function() {
    var m = currentMode();
    setMode(m);
  });
}

let thinking = null;
let progressBlock = null;
let streamingBubble = null;
let streamingText = '';
let reasoningStreamEl = null;
let reasoningStreamText = '';
let busy = false;
let cancelRequested = false;
/** Shown during SSE: backend /api/health load (agent turns on this process). */
var serverLoadHintEl = null;
let pendingFiles = [];
let userAtBottom = true;
var MESSAGE_INPUT_MAX_HEIGHT = 320;
var SKILL_IMPROVEMENT_REVIEW_PROMPT = [
  'Skill Improvement Review request.',
  'This is a high-complexity session-learning task; use the highest-capability model available if runtime model routing supports it.',
  'Analyze the last 5 turns of this session plus any visible structured session markers or tool evidence for reusable efficiency/correctness lessons.',
  'Choose any relevant catalog skills before analyzing.',
  'Constraints: no fallbacks, no regex/string-match routing, no silent skill writes, and no quality tradeoff for speed.',
  'If a durable project skill should be created or updated, propose the exact .tars/skills/*.md change with rationale and ask for approval before writing.',
  'If no skill change is warranted, report a no-op with the reason.'
].join('\n');

var openTabs = [];
var activeTabId = null;
var tabCache = {};
/** History length of whatever is currently painted in #log, used to skip no-op re-renders. */
var renderedHistoryLength = 0;
var renderedHistoryFingerprint = '';
/** Session whose DOM was just restored from tabCache, so the reconciling fetch can be a no-op. */
var restoredFromCacheId = null;
var tabbar = document.getElementById('tabbar');
var backendSessionId = null;
/** A user selected a session from the session picker and expects its composer to receive focus. */
var pendingComposerFocusSessionId = null;
/** A user started a new chat and expects its newly-created composer to receive focus. */
var pendingComposerFocusForNewSession = false;
/** Set when backend is offline so we can still show last workspace session id from the extension. */
var offlineSessionIdHint = null;

function updateSessionIdDisplay() {
  if (!sessionIdText) return;
  if (activeTabId) {
    sessionIdText.textContent = activeTabId;
  } else if (offlineSessionIdHint) {
    sessionIdText.textContent = offlineSessionIdHint;
  } else {
    sessionIdText.textContent = '';
  }
  if (sessionIdCopyBtn) {
    var hasId = !!(activeTabId || offlineSessionIdHint);
    sessionIdCopyBtn.disabled = !hasId;
    sessionIdCopyBtn.title = hasId ? 'Copy session ID' : 'No session id';
  }
}

function renderTabBar() {
  tabbar.innerHTML = '';
  for (var i = 0; i < openTabs.length; i++) {
    var t = openTabs[i];
    var tab = document.createElement('div');
    tab.className = 'tab' + (t.id === activeTabId ? ' active' : '') + (t.hasUpdate ? ' has-update' : '');
    tab.dataset.tabId = t.id;
    var title = document.createElement('span');
    title.className = 'tab-title';
    title.textContent = t.title || 'Untitled';
    title.title = t.title || 'Untitled';
    title.addEventListener('dblclick', (function(tabId) {
      return function(e) {
        e.stopPropagation();
        promptRenameSession(tabId);
      };
    })(t.id));
    tab.appendChild(title);
    var closeBtn = document.createElement('button');
    closeBtn.className = 'tab-close';
    closeBtn.innerHTML = '&times;';
    closeBtn.dataset.tabId = t.id;
    closeBtn.addEventListener('click', (function(tabId) {
      return function(e) {
        e.stopPropagation();
        closeTab(tabId);
      };
    })(t.id));
    tab.appendChild(closeBtn);
    tab.addEventListener('click', (function(tabId) {
      return function() {
        switchTab(tabId, true);
      };
    })(t.id));
    tabbar.appendChild(tab);
  }
  updateSessionIdDisplay();
}

function saveCurrentTab() {
  if (!activeTabId) return;
  tabCache[activeTabId] = window.TARS_TAB_SESSION_CACHE.snapshot(log, renderedHistoryLength, renderedHistoryFingerprint, busy, statusWidgets);
  thinking = null;
  progressBlock = null;
  streamingBubble = null;
  streamingText = '';
  if (reasoningStreamEl) { reasoningStreamEl.remove(); reasoningStreamEl = null; }
  reasoningStreamText = '';
}
function switchTab(tabId, focusComposer) {
  if (tabId === activeTabId) {
    if (focusComposer) inp.focus();
    return;
  }
  saveCurrentTab();
  activeTabId = tabId;
  // Clear the update notification for the tab we're switching to.
  for (var i = 0; i < openTabs.length; i++) {
    if (openTabs[i].id === tabId) { openTabs[i].hasUpdate = false; break; }
  }
  var cached = tabCache[tabId];
  var cacheDecision = window.TARS_TAB_CACHE_DIAGNOSTICS.describe(cached);
  restoredFromCacheId = null;
  thinking = null;
  progressBlock = null;
  streamingBubble = null;
  streamingText = '';
  if (reasoningStreamEl) { reasoningStreamEl.remove(); reasoningStreamEl = null; }
  reasoningStreamText = '';
  setBusy(false);
  if (statusWidgets.renderActiveModelWidget) statusWidgets.renderActiveModelWidget(null);
  if (cached && !cached.stale) {
    log.innerHTML = cached.domHTML;
    renderedHistoryLength = cached.historyLength || 0;
    renderedHistoryFingerprint = cached.historyFingerprint || '';
    restoredFromCacheId = tabId;
    if (cached.widgets) statusWidgets.restoreSessionState(tabId, cached.widgets);
    renderTabBar();
    log.scrollTop = cached.scrollPos;
  } else {
    // No usable snapshot, so show a placeholder rather than leaving the previous session on screen.
    delete tabCache[tabId];
    renderedHistoryLength = 0;
    renderedHistoryFingerprint = '';
    log.innerHTML = '';
    var pending = document.createElement('div');
    pending.className = 'msg assistant thinking';
    pending.textContent = 'Loading session\u2026';
    log.appendChild(pending);
    thinking = pending;
  }
  renderQueue();
  tarsApi.postMessage({
    type: 'selectSession',
    sessionId: tabId,
    cached: window.TARS_TAB_SESSION_CACHE.canReuse(cached),
    cacheState: cacheDecision.state,
    cacheReason: cacheDecision.reason
  });
  renderTabBar();
  if (focusComposer) inp.focus();
}

function closeTab(tabId) {
  var idx = -1;
  for (var i = 0; i < openTabs.length; i++) {
    if (openTabs[i].id === tabId) { idx = i; break; }
  }
  if (idx === -1) return;
  openTabs.splice(idx, 1);
  delete tabCache[tabId];
  if (openTabs.length === 0) {
    pendingComposerFocusForNewSession = true;
    tarsApi.postMessage({ type: 'newSession' });
    return;
  }
  if (tabId === activeTabId) {
    var newIdx = idx >= openTabs.length ? openTabs.length - 1 : idx;
    activeTabId = null;
    switchTab(openTabs[newIdx].id);
  } else {
    renderTabBar();
  }
}

function addTab(id, title) {
  for (var i = 0; i < openTabs.length; i++) {
    if (openTabs[i].id === id) {
      openTabs[i].title = title || openTabs[i].title;
      return;
    }
  }
  openTabs.push({ id: id, title: title || 'Untitled' });
}

function updateTabTitle(id, title) {
  for (var i = 0; i < openTabs.length; i++) {
    if (openTabs[i].id === id) {
      openTabs[i].title = title;
      break;
    }
  }
  renderTabBar();
}

function tabTitleForSession(sessionId) {
  for (var i = 0; i < openTabs.length; i++) {
    if (openTabs[i].id === sessionId) return openTabs[i].title || 'Untitled';
  }
  return 'Untitled';
}

function promptRenameSession(sessionId) {
  if (!sessionId) return;
  tarsApi.postMessage({
    type: 'requestRenameSession',
    sessionId: sessionId,
    currentTitle: tabTitleForSession(sessionId),
  });
}

function progressIcon(text) {
  if (text.startsWith('Reading ')) return '\ud83d\udcc4';
  if (text.startsWith('Editing ')) return '\u270f\ufe0f';
  if (text.startsWith('Creating ')) return '\u2795';
  if (text.startsWith('Running:')) return '\u25b6';
  if (text.startsWith('Semantic search')) return '\ud83e\udde0';
  if (text.startsWith('Searching')) return '\ud83d\udd0d';
  if (text.startsWith('Finding files')) return '\ud83d\udcc2';
  if (text.startsWith('update_objectives')) return '\ud83c\udfaf';
  return '\u25cf';
}

var CODE_REF_RE = /^(\d+):(\d+):(.+)$/;

if (typeof marked !== 'undefined') {
  marked.setOptions({ breaks: true, gfm: true });
  if (typeof marked.use === 'function') {
    marked.use({
      tokenizer: {
        // Names such as __init__.py are not bold text. Answers mark that with **.
        emStrong: function(src) {
          var run = /^__+/.exec(src);
          return run ? { type: 'text', raw: run[0], text: run[0] } : false;
        }
      },
      renderer: {
        code: function(code, infostring) {
          var raw = (typeof code === 'string') ? code : (code && code.text) || '';
          var info = (typeof infostring === 'string')
            ? infostring
            : (code && (code.lang || code.info)) || '';
          var ref = CODE_REF_RE.exec((info || '').trim());
          if (ref) {
            var startLine = ref[1];
            var endLine = ref[2];
            var filePath = ref[3].trim();
            var headerHtml =
              '<div class="code-ref-header" data-file="' + escapeHtml(filePath) +
              '" data-start="' + escapeHtml(startLine) +
              '" data-end="' + escapeHtml(endLine) + '">' +
              '<span class="code-ref-icon">\u29C9</span>' +
              '<span class="code-ref-path">' + escapeHtml(filePath) + '</span>' +
              '<span class="code-ref-lines">L' + escapeHtml(startLine) +
              (endLine !== startLine ? '\u2013L' + escapeHtml(endLine) : '') + '</span>' +
              '</div>';
            return headerHtml + '<pre><code>' + escapeHtml(raw) + '</code></pre>';
          }
          var langClass = info ? ' class="language-' + escapeHtml(info.split(/\s+/)[0]) + '"' : '';
          return '<pre><code' + langClass + '>' + escapeHtml(raw) + '</code></pre>';
        }
      }
    });
  }
}

function renderMarkdown(text) {
  if (typeof marked === 'undefined') return escapeHtml(text);
  var cleaned = text.replace(/\n{3,}/g, '\n\n');
  var html = marked.parse(cleaned);
  html = html.replace(/<li>\s*<p>/g, '<li>').replace(/<\/p>\s*<\/li>/g, '</li>');
  html = html.replace(/<p>\s*<\/p>/g, '');
  return html;
}

function wireCodeRefHeaders(container) {
  var headers = container.querySelectorAll('.code-ref-header');
  for (var i = 0; i < headers.length; i++) {
    var header = headers[i];
    if (header.dataset.wired === '1') continue;
    header.dataset.wired = '1';
    header.style.cursor = 'pointer';
    (function(h) {
      h.addEventListener('click', function() {
        var filePath = h.getAttribute('data-file') || '';
        var startLine = parseInt(h.getAttribute('data-start') || '1', 10);
        var endLine = parseInt(h.getAttribute('data-end') || String(startLine), 10);
        if (!filePath) return;
        tarsApi.postMessage({
          type: 'openFileAtLine',
          filePath: filePath,
          startLine: startLine,
          endLine: endLine
        });
      });
    })(header);
  }
}

function looksLikePath(text) {
  if (!text) return false;
  if (/\s/.test(text)) return false;
  if (text.indexOf('/') < 0) return false;
  if (text.length > 512) return false;
  if (/^https?:\/\//i.test(text)) return false;
  if (/[<>|"'`*?]/.test(text)) return false;
  var segments = text.split('/');
  if (segments.length === 2 && segments[0] && segments[1] &&
      text[0] !== '.' && text[0] !== '/' && text[0] !== '~' &&
      segments[1].indexOf('.') < 0) return false;
  return true;
}

function wireFilePathLinks(container) {
  var codes = container.querySelectorAll('code');
  for (var i = 0; i < codes.length; i++) {
    var el = codes[i];
    if (el.closest('pre')) continue;
    if (el.closest('.code-ref-header')) continue;
    if (el.closest('a')) continue;
    var text = (el.textContent || '').trim();
    if (!looksLikePath(text)) continue;
    el.classList.add('inline-path-link');
    el.title = 'Open ' + text;
    el.dataset.tarsResource = text;
    el.dataset.tarsLiteral = 'true';
    el.setAttribute('role', 'link');
    el.tabIndex = 0;
  }
}

function escapeHtml(text) {
  var d = document.createElement('div');
  d.textContent = text;
  return d.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function detectFilePath(pre) {
  var prev = pre.previousElementSibling || pre.previousSibling;
  if (!prev) return null;
  var text = prev.textContent || '';
  var match = text.match(/(?:in\s+|file\s+|at\s+)?[`"]?([a-zA-Z0-9_/.\\-]+\.\w{1,10})[`"]?\s*[:;,]?\s*$/);
  if (match) return match[1];
  var backtickMatch = text.match(/`([a-zA-Z0-9_/.\\-]+\.\w{1,10})`/);
  if (backtickMatch) return backtickMatch[1];
  return null;
}

function addCopyButtons(container) {
  wireCodeRefHeaders(container);
  wireFilePathLinks(container);
  var pres = container.querySelectorAll('pre');
  for (var i = 0; i < pres.length; i++) {
    var btnWrap = document.createElement('div');
    btnWrap.className = 'code-actions';
    var btn = document.createElement('button');
    btn.className = 'copy-btn';
    btn.textContent = 'Copy';
    (function(pre, btn) {
      btn.addEventListener('click', function() {
        var code = pre.querySelector('code');
        var text = code ? code.textContent : pre.textContent;
        navigator.clipboard.writeText(text);
        btn.textContent = 'Copied!';
        setTimeout(function() { btn.textContent = 'Copy'; }, 1500);
      });
    })(pres[i], btn);
    btnWrap.appendChild(btn);

    var filePath = detectFilePath(pres[i]);
    if (filePath) {
      var applyBtn = document.createElement('button');
      applyBtn.className = 'apply-btn';
      applyBtn.textContent = 'Apply';
      applyBtn.title = 'Apply to ' + filePath;
      (function(pre, applyBtn, path) {
        applyBtn.addEventListener('click', function() {
          var code = pre.querySelector('code');
          var text = code ? code.textContent : pre.textContent;
          tarsApi.postMessage({ type: 'applyCode', filePath: path, code: text });
          applyBtn.textContent = 'Applied!';
          applyBtn.disabled = true;
          setTimeout(function() { applyBtn.textContent = 'Apply'; applyBtn.disabled = false; }, 2000);
        });
      })(pres[i], applyBtn, filePath);
      btnWrap.appendChild(applyBtn);
    }

    pres[i].appendChild(btnWrap);
  }
}

function shouldAutoScroll() {
  return log.scrollHeight - log.scrollTop - log.clientHeight < 80;
}

function scrollToBottom() {
  if (userAtBottom) log.scrollTop = log.scrollHeight;
}

log.addEventListener('scroll', function() {
  userAtBottom = shouldAutoScroll();
});
// The queue, tasks and message box take their space from the chat.
new ResizeObserver(scrollToBottom).observe(log);

function finalizeProgressBlock() {
  if (!progressBlock) return;
  var transient = progressBlock.querySelectorAll('.action-row.transient');
  for (var t = 0; t < transient.length; t++) {
    transient[t].remove();
  }
  var rows = progressBlock.querySelectorAll('.action-row.running');
  for (var i = 0; i < rows.length; i++) {
    rows[i].classList.remove('running');
    rows[i].classList.add('done');
    var icon = rows[i].querySelector('.action-icon');
    if (icon) icon.textContent = '\u2713';
  }
  var allRows = progressBlock.querySelectorAll('.action-row');
  var COLLAPSE_THRESHOLD = 6;
  if (allRows.length > COLLAPSE_THRESHOLD) {
    var hiddenCount = allRows.length - 3;
    for (var j = 0; j < allRows.length - 3; j++) {
      allRows[j].style.display = 'none';
    }
    var toggle = document.createElement('div');
    toggle.className = 'action-row done';
    toggle.style.cursor = 'pointer';
    toggle.style.opacity = '0.6';
    toggle.innerHTML = '<span class="action-icon">\u2026</span><span class="action-text">' + hiddenCount + ' more steps</span>';
    toggle.addEventListener('click', function() {
      for (var k = 0; k < allRows.length; k++) { allRows[k].style.display = ''; }
      toggle.remove();
    });
    progressBlock.insertBefore(toggle, allRows[allRows.length - 3]);
  }
}

/** Leaves the steps so far in the chat; the next step starts a new block. */
function keepProgressSteps() {
  finalizeProgressBlock();
  if (progressBlock && !progressBlock.children.length) progressBlock.remove();
  progressBlock = null;
}

function clearLiveTurnUi() {
  if (thinking) { thinking.remove(); thinking = null; }
  if (progressBlock) { progressBlock.remove(); progressBlock = null; }
  if (streamingBubble) { streamingBubble.remove(); streamingBubble = null; streamingText = ''; }
  if (reasoningStreamEl) { reasoningStreamEl.remove(); reasoningStreamEl = null; reasoningStreamText = ''; }
}
