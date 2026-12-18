(function() {
  function isUnsafeKey(key) {
    return typeof key !== 'string' || key === '__proto__' || key === 'constructor' || key === 'prototype';
  }

  function getOwnSnapshot(tabCache, sessionId) {
    if (!tabCache || isUnsafeKey(sessionId)) return null;
    if (!Object.prototype.hasOwnProperty.call(tabCache, sessionId)) return null;
    return tabCache[sessionId];
  }

  function describe(snapshot) {
    if (!snapshot) return { state: 'missing', reason: 'no saved tab snapshot' };
    if (snapshot.stale) return { state: 'stale', reason: snapshot.staleReason || 'stale reason was not recorded' };
    return { state: 'valid', reason: 'saved tab snapshot is current' };
  }

  function recordInvalidation(snapshot, sessionId, reason, postMessage) {
    if (!snapshot || typeof snapshot !== 'object' || snapshot.stale) return;
    snapshot.stale = true;
    snapshot.staleReason = reason;
    postMessage({ type: 'cachedTabInvalidated', sessionId: sessionId, reason: reason });
  }

  window.TARS_TAB_CACHE_DIAGNOSTICS = {
    describe: describe,
    invalidate: function(tabCache, sessionId, reason, postMessage) {
      recordInvalidation(getOwnSnapshot(tabCache, sessionId), sessionId, reason, postMessage);
    },
    replaceWithStale: function(tabCache, sessionId, reason, postMessage) {
      if (!tabCache || isUnsafeKey(sessionId)) return;
      var existing = getOwnSnapshot(tabCache, sessionId);
      if (existing && existing.stale) return;
      tabCache[sessionId] = { stale: true, staleReason: reason };
      postMessage({ type: 'cachedTabInvalidated', sessionId: sessionId, reason: reason });
    }
  };
})();
