(function() {
  function describe(snapshot) {
    if (!snapshot) return { state: 'missing', reason: 'no saved tab snapshot' };
    if (snapshot.stale) return { state: 'stale', reason: snapshot.staleReason || 'stale reason was not recorded' };
    return { state: 'valid', reason: 'saved tab snapshot is current' };
  }

  function recordInvalidation(snapshot, sessionId, reason, postMessage) {
    if (!snapshot || snapshot.stale) return;
    snapshot.stale = true;
    snapshot.staleReason = reason;
    postMessage({ type: 'cachedTabInvalidated', sessionId: sessionId, reason: reason });
  }

  window.TARS_TAB_CACHE_DIAGNOSTICS = {
    describe: describe,
    invalidate: function(tabCache, sessionId, reason, postMessage) {
      recordInvalidation(tabCache[sessionId], sessionId, reason, postMessage);
    },
    replaceWithStale: function(tabCache, sessionId, reason, postMessage) {
      if (tabCache[sessionId] && tabCache[sessionId].stale) return;
      tabCache[sessionId] = { stale: true, staleReason: reason };
      postMessage({ type: 'cachedTabInvalidated', sessionId: sessionId, reason: reason });
    }
  };
})();
