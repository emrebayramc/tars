(function() {
  window.addEventListener('message', function(event) {
    var message = event.data || {};
    if (message.type !== 'repositoryDeleted') return;
    var ids = new Set(Array.isArray(message.sessionIds) ? message.sessionIds.map(String) : []);
    for (var id of ids) delete tabCache[id];
    openTabs = openTabs.filter(function(tab) { return !ids.has(String(tab.id)); });
    if (ids.has(String(activeTabId))) {
      activeTabId = null;
      backendSessionId = null;
      restoredFromCacheId = null;
      renderedHistoryLength = 0;
      log.replaceChildren();
      if (openTabs.length) switchTab(openTabs[0].id);
      else renderTabBar();
    } else renderTabBar();
  });
})();
