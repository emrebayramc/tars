(function() {
  function snapshot(log, historyLength, historyFingerprint, busy, widgets) {
    return {
      scrollPos: log.scrollTop,
      domHTML: log.innerHTML,
      historyLength: historyLength,
      historyFingerprint: historyFingerprint,
      stale: busy,
      staleReason: busy ? 'active turn when tab was hidden' : '',
      widgets: widgets.captureSessionState()
    };
  }

  function canReuse(cached) {
    return !!(cached && !cached.stale && cached.widgets);
  }

  window.TARS_TAB_SESSION_CACHE = { snapshot: snapshot, canReuse: canReuse };
})();
