(function() {
  const api = acquireVsCodeApi();
  const connection = document.getElementById('connection');
  document.getElementById('newSession').addEventListener('click', () => api.postMessage({ type: 'desktop.home' }));
  document.getElementById('settings').addEventListener('click', () => api.postMessage({ type: 'desktop.settings' }));
  connection.addEventListener('click', () => api.postMessage({ type: 'desktop.connection' }));
  window.addEventListener('message', ({ data }) => {
    if (data?.type !== 'desktop.state') return;
    document.body.classList.toggle('home', data.home);
    connection.textContent = data.backend.label;
    connection.className = data.backend.online === undefined ? '' : data.backend.online ? 'online' : 'offline';
  });
})();
