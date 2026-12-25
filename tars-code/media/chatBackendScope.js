(function() {
  var filesByScope = new Map();

  window.addEventListener('message', function(event) {
    var message = event.data || {};
    if (message.type !== 'backendContext' || !message.backendScope ||
        message.backendScope === window.TARS_CHAT_BACKEND_SCOPE) return;
    var previousScope = window.TARS_CHAT_BACKEND_SCOPE;
    if (previousScope) {
      filesByScope.set(previousScope, pendingFiles);
    }
    window.TARS_CHAT_BACKEND_SCOPE = message.backendScope;
    pendingFiles = filesByScope.get(message.backendScope) || [];
    openTabs = [];
    tabCache = {};
    activeTabId = null;
    backendSessionId = null;
    offlineSessionIdHint = null;
    restoredFromCacheId = null;
    pendingComposerFocusSessionId = null;
    pendingComposerFocusForNewSession = false;
    renderedHistoryLength = 0;
    renderedHistoryFingerprint = '';
    thinking = null;
    progressBlock = null;
    streamingBubble = null;
    streamingText = '';
    reasoningStreamEl = null;
    reasoningStreamText = '';
    log.replaceChildren();
    setBusy(false);
    renderThumbs();
    renderTabBar();
    renderQueue();
  });
})();
