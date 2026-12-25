(function() {
  var api = window.TARS_WEBVIEW_API;
  var input = document.getElementById('input');
  var tabbar = document.getElementById('tabbar');
  if (!api || !input) return;

  var state = api.getState() || {};
  var drafts = state.composerDrafts || {};
  var shownSessionId = null;
  var backendScope = '';
  var restoring = false;

  function sessionId() {
    return typeof activeTabId === 'string' ? activeTabId : '';
  }

  function draftKey(id) {
    return backendScope + ':' + id;
  }

  function persist() {
    api.setState(Object.assign({}, api.getState() || {}, { composerDrafts: drafts }));
  }

  function migrateDrafts(legacyScope, nextScope) {
    if (!legacyScope || legacyScope === nextScope) return;
    var prefix = legacyScope + ':';
    var changed = false;
    Object.keys(drafts).forEach(function(key) {
      if (key.indexOf(prefix) !== 0) return;
      var nextKey = nextScope + ':' + key.slice(prefix.length);
      if (!Object.prototype.hasOwnProperty.call(drafts, nextKey)) drafts[nextKey] = drafts[key];
      delete drafts[key];
      changed = true;
    });
    if (changed) persist();
  }

  function save() {
    var id = sessionId();
    if (!id || !backendScope || restoring) return;
    var key = draftKey(id);
    // Keep an empty entry authoritative over older saved drafts.
    drafts[key] = input.value;
    persist();
  }

  function showDraft(value) {
    // Synthetic input updates sizing and buttons, but must not save cleared UI over a draft.
    restoring = true;
    try {
      input.value = value;
      input.dispatchEvent(new Event('input'));
    } finally {
      restoring = false;
    }
  }

  function restore() {
    var id = sessionId();
    if (!backendScope || !id || id === shownSessionId) return;
    shownSessionId = id;
    showDraft(drafts[draftKey(id)] || '');
  }

  input.addEventListener('input', save);
  input.addEventListener('keydown', function(event) {
    if (event.key === 'Enter' && !event.shiftKey) save();
  });
  document.getElementById('send').addEventListener('click', save);
  document.getElementById('queueForLater').addEventListener('click', save);
  tabbar.addEventListener('click', restore);
  new MutationObserver(restore).observe(tabbar, { childList: true });
  window.addEventListener('message', function(event) {
    var message = event.data || {};
    if (message.type !== 'backendContext' && message.backendScope &&
        message.backendScope !== backendScope) return;
    if (message.type === 'backendContext') {
      if (!message.backendScope || message.backendScope === backendScope) return;
      migrateDrafts(message.legacyBackendScope, message.backendScope);
      backendScope = message.backendScope;
      shownSessionId = null;
      showDraft('');
      restore();
    } else if (message.type === 'loadSession' && message.loading !== true && message.sessionId && backendScope) {
      var id = String(message.sessionId);
      if (Object.prototype.hasOwnProperty.call(drafts, id)) {
        var key = draftKey(id);
        if (!Object.prototype.hasOwnProperty.call(drafts, key)) drafts[key] = drafts[id];
        delete drafts[id];
        persist();
        if (id === sessionId()) shownSessionId = null;
      }
      restore();
    } else if (message.type === 'repositoryDeleted') {
      var ids = Array.isArray(message.sessionIds) ? message.sessionIds.map(String) : [];
      ids.forEach(function(id) {
        delete drafts[draftKey(id)];
        delete drafts[id];
      });
      persist();
      if (ids.indexOf(sessionId()) !== -1) {
        shownSessionId = null;
        showDraft('');
      }
    } else {
      restore();
    }
  });
  restore();
})();
