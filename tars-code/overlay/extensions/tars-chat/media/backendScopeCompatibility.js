(function() {
  var waiting = null;
  var buffered = [];
  var checked = new Set();
  var replayingContext = false;
  var requestId = 0;
  var blocked = false;
  var timer = null;
  var notice = null;
  var noticeText = null;
  var MAX_BUFFERED_EVENTS = 128;
  var LOOKUP_TIMEOUT_MS = 10000;

  function showNotice(text) {
    if (!notice) {
      notice = document.createElement('dialog');
      notice.setAttribute('aria-label', 'Backend state recovery');
      noticeText = document.createElement('p');
      var reload = document.createElement('button');
      reload.textContent = 'Reload chat';
      reload.addEventListener('click', function() {
        fail('Reloading chat. Saved backend data has not been changed.');
        vsc.postMessage({ type: 'reloadSession' });
      });
      notice.addEventListener('cancel', function(event) { event.preventDefault(); });
      notice.append(noticeText, reload);
      document.body.appendChild(notice);
      notice.showModal();
    }
    noticeText.textContent = text;
  }

  function clearPending() {
    clearTimeout(timer);
    timer = null;
    waiting = null;
    buffered = [];
  }

  function fail(reason) {
    clearPending();
    // Do not release events into consumers that would save an empty replacement.
    blocked = true;
    showNotice(reason + ' Backend state recovery is paused; reload chat to try again.');
  }

  function releaseNotice() {
    blocked = false;
    document.body.inert = false;
    if (notice) {
      notice.close();
      notice.remove();
      notice = null;
      noticeText = null;
    }
  }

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
      if (!waiting || message.requestId !== waiting.requestId ||
          message.backendScope !== waiting.context.backendScope) return;
      if (message.status !== 'ok') {
        fail(message.status === 'stale' ? 'The backend changed during recovery.' : 'The compatibility lookup failed.');
        return;
      }
      if (message.legacyBackendScope && waiting.scopes.indexOf(message.legacyBackendScope) === -1) {
        fail('The compatibility reply did not match the requested stored scopes.');
        return;
      }
      var context = waiting.context;
      var pending = buffered;
      clearPending();
      checked.add(context.backendScope);
      if (message.legacyBackendScope) context = Object.assign({}, context, {
        legacyBackendScope: message.legacyBackendScope,
      });
      releaseNotice();
      replayingContext = true;
      try { dispatch(context); } finally { replayingContext = false; }
      pending.forEach(dispatch);
      return;
    }
    // Coalesce same-scope contexts; only a different backend discards pending events.
    if (message.type === 'backendContext' && message.backendScope) {
      if (waiting && waiting.context.backendScope === message.backendScope) {
        event.stopImmediatePropagation();
        waiting.context = message;
        return;
      }
      clearPending();
      var scopes = checked.has(message.backendScope) ? [] : storedScopes(message.backendScope);
      if (!scopes.length) {
        releaseNotice();
        return;
      }
      event.stopImmediatePropagation();
      blocked = true;
      // Block interaction silently while pending; the modal is reserved for failures.
      document.body.inert = true;
      waiting = { context: message, scopes: scopes, requestId: ++requestId };
      timer = setTimeout(function() { fail('The compatibility lookup timed out.'); }, LOOKUP_TIMEOUT_MS);
      try {
        vsc.postMessage({
          type: 'resolveBackendScopeCompatibility', requestId: waiting.requestId,
          backendScope: message.backendScope, storedScopes: scopes,
        });
      } catch (error) {
        fail('The compatibility request could not be sent.');
      }
      return;
    }
    if (blocked) {
      event.stopImmediatePropagation();
      if (!waiting) return;
      if (message.backendScope && message.backendScope !== waiting.context.backendScope) return;
      if (buffered.length >= MAX_BUFFERED_EVENTS) {
        fail('Too many events arrived before backend recovery completed.');
        return;
      }
      buffered.push(message);
    }
  }, true);
})();
