var queuedMessage = window.TARS_QUEUED_MESSAGES.restore(vsc);
var queuedBackendScope = '';
var pendingQueueOriginId = '';
var queuedSendNowTargets = new Map();
var drainingSessions = new Set();
var resumeQueueAfterDrain = new Set();

function deferQueueUntilDrained(sessionId) {
  drainingSessions.add(sessionId);
  resumeQueueAfterDrain.add(sessionId);
}

function queuedSendNowPending(sessionId) {
  return queuedSendNowTargets.has(sessionId);
}

function requestQueuedSendNow(item) {
  var sessionId = item.sessionId;
  if (queuedSendNowPending(sessionId) && !resumeQueueAfterDrain.has(sessionId)) return;
  queuedSendNowTargets.set(sessionId, item.id);
  if (busy) {
    if (!cancelRequested) requestCancel();
    return;
  }
  resumeQueueAfterDrain.add(sessionId);
  resumeDrainedQueue(sessionId);
}

function resumeDrainedQueue(sessionId) {
  if (sessionId !== queueSessionId() || busy || drainingSessions.has(sessionId) ||
      !resumeQueueAfterDrain.delete(sessionId)) return false;
  var target = queuedSendNowTargets.get(sessionId);
  queuedSendNowTargets.delete(sessionId);
  if (target) {
    var index = window.TARS_QUEUED_MESSAGES.firstIndex(queuedMessage, sessionId);
    if (index === -1 || queuedMessage[index].id !== target || queuedMessage[index].backendUnverified) return true;
    if (queuedMessage[index].migrationRetryBlocked) {
      delete queuedMessage[index].migrationRetryBlocked;
      queuedMessage[index].retryBlocked = false;
      queuedMessage[index].sending = false;
      saveQueuedMessages();
    } else {
      releaseSendingQueue(sessionId);
    }
  }
  flushQueue();
  return true;
}

function reconcileQueueOnLoad(message) {
  var sessionId = message.sessionId;
  if (message.loading === true || !sessionId) return;
  if (message.sessionDraining === true) deferQueueUntilDrained(sessionId);
  else if (message.sessionDraining === false) drainingSessions.delete(sessionId);
  reconcileQueuedMessages(sessionId, message.acceptedQueuedMessageIds, message.acceptedQueueOriginIds, message.turnActive === true);
  if (!Array.isArray(message.acceptedQueuedMessageIds) || message.turnActive === true) return;
  Promise.resolve().then(function() {
    if (activeTabId === sessionId && !busy && !resumeDrainedQueue(sessionId) && !queuedSendNowPending(sessionId)) flushQueue();
  });
}

function handleSessionDrain(message) {
  var sessionId = message.sessionId;
  if (!sessionId) return;
  if (message.draining) {
    drainingSessions.add(sessionId);
  } else {
    drainingSessions.delete(sessionId);
    resumeDrainedQueue(sessionId);
  }
}

function handleQueuedChatDeferred(message) {
  var sessionId = message.sessionId;
  var item = queuedMessage.find(function(entry) {
    return entry.sessionId === sessionId && entry.id === message.queuedMessageId;
  });
  if (!item) return;
  item.sending = false;
  item.retryBlocked = !!(item.migrationRetryBlocked || item.backendUnverified);
  deferQueueUntilDrained(sessionId);
  saveQueuedMessages();
  if (sessionId !== queueSessionId()) {
    window.TARS_TAB_CACHE_DIAGNOSTICS.invalidate(tabCache, sessionId, 'queued message deferred', vsc.postMessage.bind(vsc));
    return;
  }
  log.querySelectorAll('.msg[data-queued-message-id]').forEach(function(row) {
    if (row.dataset.queuedMessageId === item.id) row.remove();
  });
  clearLiveTurnUi();
  setBusy(false);
  renderQueue();
}

function handleChatCancelled(message) {
  var sessionId = message.sessionId || queueSessionId();
  var draining = message.confirmed === true && message.sessionDraining === true;
  if (draining) {
    deferQueueUntilDrained(sessionId);
  } else if (message.confirmed === true) {
    drainingSessions.delete(sessionId);
  } else {
    resumeQueueAfterDrain.delete(sessionId);
    queuedSendNowTargets.delete(sessionId);
  }
  var released = releaseSendingQueue(sessionId, true);
  if (message.confirmed === true && (queuedSendNowPending(sessionId) || (!released && !draining))) {
    resumeQueueAfterDrain.add(sessionId);
  }
  if (sessionId !== queueSessionId()) return;
  if (!busy && !queuedSendNowPending(sessionId) && !draining && message.confirmed === true) {
    resumeDrainedQueue(sessionId);
    return;
  }
  clearLiveTurnUi();
  if (draining) addMsg('cancelled', 'Cancelled. The previous worker is still stopping.');
  else if (message.confirmed === true) addMsg('cancelled', '\u2014 cancelled \u2014');
  else addMsg('error', 'Cancellation was not confirmed. Check the session before retrying.');
  setBusy(false);
  resumeDrainedQueue(sessionId);
}

function saveQueuedMessages(byScope) {
  var state = vsc.getState() || {};
  if (!queuedBackendScope) {
    window.TARS_QUEUED_MESSAGES.persist(vsc, queuedMessage);
    return;
  }
  byScope = byScope || Object.assign({}, state.queuedMessagesByBackend || {});
  byScope[queuedBackendScope] = queuedMessage;
  vsc.setState(Object.assign({}, state, {
    queuedMessagesByBackend: byScope,
    queuedMessageScope: queuedBackendScope,
    queuedMessages: queuedMessage
  }));
}

window.addEventListener('message', function(event) {
  var message = event.data || {};
  var nextScope = message.backendScope;
  if (message.type !== 'backendContext' || !nextScope || nextScope === queuedBackendScope) return;
  var state = vsc.getState() || {};
  var byScope = Object.assign({}, state.queuedMessagesByBackend || {});
  if (queuedBackendScope) byScope[queuedBackendScope] = queuedMessage;
  else if (state.queuedMessageScope && !Object.prototype.hasOwnProperty.call(byScope, state.queuedMessageScope)) {
    // Retain a scoped raw queue even when the first context belongs to another backend.
    byScope[state.queuedMessageScope] = queuedMessage;
  }
  var hasCurrent = Object.prototype.hasOwnProperty.call(byScope, nextScope);
  var legacyScope = message.legacyBackendScope;
  var nextQueue = hasCurrent ? byScope[nextScope] :
    state.queuedMessageScope === nextScope ? queuedMessage : undefined;
  if (!hasCurrent && state.queuedMessageScope !== nextScope && legacyScope && legacyScope !== nextScope) {
    var legacyQueue = Object.prototype.hasOwnProperty.call(byScope, legacyScope) ? byScope[legacyScope] :
      state.queuedMessageScope === legacyScope ? queuedMessage : undefined;
    if (Array.isArray(legacyQueue)) {
      nextQueue = legacyQueue.map(function(item) {
        return Object.assign({}, item, {
          sending: false,
          retryBlocked: true,
          migrationRetryBlocked: true
        });
      });
    }
  }
  // Only the first context can recover pre-scope messages; their backend is unknown.
  if (!queuedBackendScope && !state.queuedMessageScope && nextQueue === undefined &&
      Object.keys(byScope).length === 0 && queuedMessage.length) {
    nextQueue = queuedMessage.map(function(item) {
      return Object.assign({}, item, {
        sending: false,
        retryBlocked: true,
        backendUnverified: true
      });
    });
  }
  // Consume even a superseded legacy entry in the same update as its replacement.
  if (legacyScope && legacyScope !== nextScope) delete byScope[legacyScope];
  queuedMessage = Array.isArray(nextQueue) ? nextQueue.map(function(item) {
    return Object.assign({}, item, {
      sending: false,
      retryBlocked: !!(item.retryBlocked || item.sending)
    });
  }) : [];
  queuedBackendScope = nextScope;
  pendingQueueOriginId = '';
  queuedSendNowTargets.clear();
  drainingSessions.clear();
  resumeQueueAfterDrain.clear();
  saveQueuedMessages(byScope);
  renderQueue();
});
