(function() {
  var STATE_KEY = 'queuedMessages';
  var PENDING_SESSION_ID = '__pending__';

  function restore(api) {
    var saved = (api.getState() || {})[STATE_KEY];
    return Array.isArray(saved) ? saved.filter(function(item) {
      return item && typeof item.sessionId === 'string' && item.sessionId && typeof item.text === 'string';
    }) : [];
  }

  function persist(api, messages) {
    api.setState(Object.assign({}, api.getState() || {}, { queuedMessages: messages }));
  }

  function forSession(messages, sessionId) {
    return messages.filter(function(item) { return item.sessionId === sessionId; });
  }

  function firstIndex(messages, sessionId) {
    return messages.findIndex(function(item) { return item.sessionId === sessionId; });
  }

  function enqueue(messages, sessionId, text, files, references, originId) {
    var item = {
      id: Date.now().toString(36) + '-' + Math.random().toString(36).slice(2),
      sessionId: sessionId, text: text, files: files, references: references, originId: originId || ''
    };
    messages.push(item);
    return item;
  }

  function beginDispatch(messages, sessionId) {
    var index = firstIndex(messages, sessionId);
    if (index === -1 || messages[index].sending || messages[index].retryBlocked ||
        messages[index].migrationRetryBlocked || messages[index].backendUnverified) return null;
    var item = messages[index];
    if (!item.id) item.id = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
    item.sending = true;
    return item;
  }

  function acknowledge(messages, sessionId, messageId) {
    var index = messages.findIndex(function(item) {
      return item.sessionId === sessionId && item.id === messageId;
    });
    if (index === -1) return false;
    messages.splice(index, 1);
    return true;
  }

  function release(messages, sessionId, retryBlocked) {
    var item = messages.find(function(entry) {
      return entry.sessionId === sessionId && (entry.sending || entry.retryBlocked);
    });
    if (!item) return false;
    item.sending = false;
    item.retryBlocked = !!(retryBlocked || item.migrationRetryBlocked || item.backendUnverified);
    return true;
  }

  function bindPending(messages, sessionId, originId) {
    if (!originId) return false;
    var changed = false;
    messages.forEach(function(item) {
      if (item.sessionId === PENDING_SESSION_ID && item.originId === originId) {
        item.sessionId = sessionId;
        changed = true;
      }
    });
    return changed;
  }

  function assignPending(messages, sessionId, messageId) {
    var item = messages.find(function(entry) { return entry.sessionId === PENDING_SESSION_ID && entry.id === messageId; });
    if (!item) return false;
    item.sessionId = sessionId;
    return true;
  }

  function reconcile(messages, sessionId, acceptedIds, turnActive) {
    var accepted = new Set(acceptedIds);
    var changed = false;
    for (var index = messages.length - 1; index >= 0; index--) {
      var item = messages[index];
      if (item.sessionId !== sessionId) continue;
      if (accepted.has(item.id)) {
        messages.splice(index, 1);
        changed = true;
      } else if (item.sending && !turnActive) {
        item.sending = false;
        item.retryBlocked = true;
        changed = true;
      }
    }
    return changed;
  }

  window.TARS_QUEUED_MESSAGES = {
    PENDING_SESSION_ID: PENDING_SESSION_ID,
    restore: restore, persist: persist, forSession: forSession, firstIndex: firstIndex,
    enqueue: enqueue, beginDispatch: beginDispatch, acknowledge: acknowledge, release: release,
    bindPending: bindPending, assignPending: assignPending, reconcile: reconcile
  };
})();
