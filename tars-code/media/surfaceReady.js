// A page that reloads asks for its content again; a new page gets it without asking.
(function() {
  const api = window.TARS_WEBVIEW_API;
  const state = api.getState() || {};
  if (state.tarsSurfaceInitialized) api.postMessage({ type: 'webviewReady' });
  else api.setState(Object.assign({}, state, { tarsSurfaceInitialized: true }));
})();
