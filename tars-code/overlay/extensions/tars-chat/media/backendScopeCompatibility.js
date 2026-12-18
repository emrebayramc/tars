(function() {
  var waiting = null;
  var buffered = [];
  var checked = new Set();
  var replayingContext = false;

  function storedScopes(nextScope) {
    var state = vsc.getState() || {};
    var scopes = new Set();
    function add(scope) {
      if (typeof scope === 'string' && scope.length === 64 && scope !== nextScope) scopes.add(scope);
    }
    Object.keys(state.composerDrafts || {}).forEach(function(key) {
      var separator = key.indexOf(':');
      if (separator === 64) add(key.slice(0, separator));
    });
    Object.keys(state.queuedMessagesByBackend || {}).forEach(add);
    Object.keys(state.turnInjectionSubmissionsByBackend || {}).forEach(add);
    add(state.queuedMessageScope);
    return Array.from(scopes);
  }

  function dispatch(message) {
    window.dispatchEvent(new MessageEvent('message', { data: message }));
  }

  // Capture before every state consumer, including listeners installed by chat.js.
  // Hold later session events until the host has matched the exact old scope.
  window.addEventListener('message', function(event) {
    if (replayingContext) return;
    var message = event.data || {};
    if (message.type === 'backendScopeCompatibility') {
      event.stopImmediatePropagation();
      if (!waiting || message.backendScope !== waiting.backendScope) return;
      var context = waiting;
      var pending = buffered;
      waiting = null;
      buffered = [];
      if (message.legacyBackendScope) context = Object.assign({}, context, {
        legacyBackendScope: message.legacyBackendScope,
      });
      replayingContext = true;
      try { dispatch(context); } finally { replayingContext = false; }
      pending.forEach(dispatch);
      return;
    }
    if (waiting) {
      event.stopImmediatePropagation();
      buffered.push(message);
      return;
    }
    if (message.type !== 'backendContext' || !message.backendScope || checked.has(message.backendScope)) return;
    checked.add(message.backendScope);
    var scopes = storedScopes(message.backendScope);
    if (!scopes.length) return;
    event.stopImmediatePropagation();
    waiting = message;
    vsc.postMessage({
      type: 'resolveBackendScopeCompatibility',
      backendScope: message.backendScope, storedScopes: scopes,
    });
  }, true);
})();
