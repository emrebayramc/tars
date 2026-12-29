(function() {
  const api = acquireTarsApi();
  const connection = document.getElementById('connection');
  document.getElementById('newSession').addEventListener('click', () => api.postMessage({ type: 'desktop.home' }));
  document.getElementById('settings').addEventListener('click', () => api.postMessage({ type: 'desktop.settings' }));
  connection.addEventListener('click', () => api.postMessage({ type: 'desktop.connection' }));

  const search = document.getElementById('chatSearch');
  const results = document.getElementById('searchResults');
  const query = () => search.value.trim();
  let searchTimer;
  let shownQuery;
  let backendScope;

  const element = (tag, className, text) => Object.assign(document.createElement(tag), { className, textContent: text });
  function drawResults(sessions, note) {
    results.replaceChildren(...sessions.map(session => {
      const button = element('button', 'search-result', '');
      button.type = 'button';
      button.title = session.title;
      button.append(element('span', 'search-title', session.title));
      if (session.excerpt) button.append(element('span', 'search-excerpt', session.excerpt));
      if (session.repository_name) button.append(element('span', 'search-project', session.repository_name));
      button.addEventListener('click', () => api.postMessage({ type: 'selectSession', sessionId: session.id }));
      return button;
    }));
    if (note) results.append(element('div', 'search-note', note));
  }
  function updateSearch() {
    clearTimeout(searchTimer);
    document.getElementById('repositoryList').hidden = !!query();
    results.hidden = !query();
    if (!query()) drawResults([]);
    else if (!results.children.length) drawResults([], 'Searching…');
    if (query()) searchTimer = setTimeout(() => api.postMessage({ type: 'searchSessions', query: query() }), 200);
  }
  const searching = () => api.postMessage({ type: 'desktop.searching' });
  search.addEventListener('focus', searching);
  search.addEventListener('input', () => { searching(); updateSearch(); });
  search.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing && shownQuery === query()) results.querySelector('button')?.click();
  });

  window.addEventListener('message', ({ data }) => {
    if (data?.type === 'desktop.search') {
      searching();
      // A hidden sidebar can take the keyboard only once it is drawn.
      requestAnimationFrame(() => search.select());
    }
    if (data?.type === 'sessionSearchResults' && data.query === query()) {
      const sessions = data.sessions ?? [];
      shownQuery = data.query;
      drawResults(sessions, data.error ?? (sessions.length ? '' : 'No chats found.'));
    }
    if (data?.type === 'sessionDeleted' && query()) updateSearch();
    if (data?.type === 'backendContext' && data.backendScope !== backendScope) {
      backendScope = data.backendScope;
      if (query()) updateSearch();
    }
    if (data?.type !== 'desktop.state') return;
    document.body.classList.toggle('home', data.home);
    connection.textContent = data.backend.label;
    connection.className = data.backend.online === undefined ? '' : data.backend.online ? 'online' : 'offline';
  });
})();
