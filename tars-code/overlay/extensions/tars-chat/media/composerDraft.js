(function() {
  var api = window.TARS_WEBVIEW_API;
  var input = document.getElementById('input');
  var tabbar = document.getElementById('tabbar');
  if (!api || !input) return;

  var state = api.getState() || {};
  var drafts = state.composerDrafts || {};
  var shownSessionId = null;
  var backendScope = '';

  function sessionId() {
    return typeof activeTabId === 'string' ? activeTabId : '';
  }

  function draftKey(id) {
    return backendScope ? backendScope + ':' + id : id;
  }

  function save() {
    var id = sessionId();
    if (!id) return;
    var key = draftKey(id);
    if (input.value) drafts[key] = input.value;
    else delete drafts[key];
    api.setState(Object.assign({}, api.getState() || {}, { composerDrafts: drafts }));
  }

  function restore() {
    var id = sessionId();
    if (!id || id === shownSessionId) return;
    shownSessionId = id;
    input.value = drafts[draftKey(id)] || '';
    input.dispatchEvent(new Event('input'));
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
      backendScope = message.backendScope;
      shownSessionId = null;
      input.value = '';
      input.dispatchEvent(new Event('input'));
    } else if (message.type === 'loadSession' && message.loading !== true && message.sessionId && backendScope) {
      var id = String(message.sessionId);
      var key = draftKey(id);
      if (!Object.prototype.hasOwnProperty.call(drafts, key) &&
          Object.prototype.hasOwnProperty.call(drafts, id)) {
        drafts[key] = drafts[id];
        delete drafts[id];
        api.setState(Object.assign({}, api.getState() || {}, { composerDrafts: drafts }));
        shownSessionId = null;
        restore();
      }
    } else if (message.type === 'repositoryDeleted') {
      var ids = Array.isArray(message.sessionIds) ? message.sessionIds.map(String) : [];
      ids.forEach(function(id) { delete drafts[draftKey(id)]; });
      api.setState(Object.assign({}, api.getState() || {}, { composerDrafts: drafts }));
      if (ids.indexOf(sessionId()) !== -1) {
        shownSessionId = null;
        input.value = '';
        input.dispatchEvent(new Event('input'));
      }
    } else {
      restore();
    }
  });
  restore();
})();
