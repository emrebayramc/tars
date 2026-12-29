(function() {
  const tarsApi = window.TARS_WEBVIEW_API = acquireTarsApi();
  const repositoryList = document.getElementById('repositoryList');
  let currentSessionId = '';
  let currentRepositoryId = '';
  let lastSessions = [];
  let lastRepositories = [];
  let showHiddenSessions = false;
  let currentScope = '';
  const expandByDefault = document.body.hasAttribute('data-expand-repositories');
  /** Repositories the user switched away from the default. */
  const toggledRepositories = new Set();
  let pullRequestCounts = {};
  const activeSessionIds = new Set();
  const loadedSessionsByRepository = new Map();
  const moreSessionsByRepository = new Map();
  // Keep newly opened chats visible until the server list catches up.
  const pendingSessions = new Map();

  function applyBackend(environment, scope) {
    if (!environment || !scope || scope === currentScope) return false;
    if (currentScope) {
      loadedSessionsByRepository.clear();
      moreSessionsByRepository.clear();
      pendingSessions.clear();
      activeSessionIds.clear();
      lastSessions = [];
      lastRepositories = [];
      showHiddenSessions = false;
    }
    currentScope = scope;
    currentSessionId = '';
    currentRepositoryId = '';
    return true;
  }

  function repositoryKey(session) {
    return String(session.repository_id || session.repositoryId || session.working_dir || session.workingDir || 'unassigned');
  }

  function repositoryName(session) {
    const reported = String(session.repository_name || session.repositoryName || '');
    if (reported) return reported;
    const workingDir = String(session.working_dir || session.workingDir || 'Unassigned workspace');
    const segments = workingDir.split(/[\\/]/).filter(Boolean);
    return segments[segments.length - 1] || workingDir;
  }

  function rememberPendingSession(sessionId, workingDir, repositoryId) {
    const id = String(sessionId || '');
    if (!id || pendingSessions.has(id)) return;
    pendingSessions.set(id, {
      id: id,
      title: 'New chat',
      updated_at: '',
      working_dir: String(workingDir || ''),
      repository_id: String(repositoryId || ''),
    });
  }

  function forgetPendingSession(sessionId) {
    pendingSessions.delete(String(sessionId || ''));
  }

  function withPendingSessions(serverSessions) {
    const merged = Array.isArray(serverSessions) ? serverSessions.slice() : [];
    const known = new Set(merged.map(function(session) { return String(session.id); }));
    for (const id of Array.from(pendingSessions.keys())) {
      if (known.has(id)) forgetPendingSession(id);
      else merged.unshift(pendingSessions.get(id));
    }
    return merged;
  }

  function withLoadedSessions(serverSessions) {
    const merged = Array.isArray(serverSessions) ? serverSessions.slice() : [];
    const known = new Set(merged.map(function(session) { return String(session.id); }));
    for (const sessions of loadedSessionsByRepository.values()) {
      for (const session of sessions) {
        if (!known.has(String(session.id))) merged.push(session);
      }
    }
    return merged;
  }

  function repositoryHasMoreSessions(group) {
    if (moreSessionsByRepository.has(group.id)) return moreSessionsByRepository.get(group.id);
    const repository = lastRepositories.find(function(entry) { return String(entry.id) === group.id; });
    return !!repository && group.sessions.length < Number(repository.session_count || 0);
  }

  function orderedSessions(sessions) {
    return (sessions || []).slice().sort(function(left, right) {
      return String(right.updated_at || '').localeCompare(String(left.updated_at || ''));
    });
  }

  function selectSession(sessionId) {
    if (sessionId) {
      tarsApi.postMessage({ type: 'selectSession', sessionId: sessionId });
    }
  }

  function setExpanded(repositoryId, expanded) {
    if (!repositoryId) return;
    if (expanded === expandByDefault) toggledRepositories.delete(repositoryId);
    else toggledRepositories.add(repositoryId);
  }

  function isExpanded(repositoryId) {
    return toggledRepositories.has(repositoryId) !== expandByDefault;
  }

  function activityDot(label) {
    const dot = document.createElement('span');
    dot.className = 'activity-dot';
    dot.setAttribute('aria-label', label);
    dot.title = label;
    return dot;
  }

  function addRepositoryButton() {
    const add = document.createElement('button');
    add.className = 'repository-add';
    add.type = 'button';
    add.title = 'Add a repository to the sidebar';
    add.setAttribute('aria-label', add.title);
    add.textContent = '+ Add repository';
    add.addEventListener('click', function() {
      tarsApi.postMessage({ type: 'addRepository' });
    });
    return add;
  }

  function collectGroups(sessions, repositories) {
    const known = Array.isArray(repositories) ? repositories : [];
    const hidden = new Set(known.filter(function(entry) { return entry.hidden || entry.unavailable; })
      .map(function(entry) { return String(entry.id); }));
    const groups = new Map();

    for (const entry of known) {
      if ((entry.hidden || entry.unavailable) && !showHiddenSessions) continue;
      groups.set(String(entry.id), {
        id: String(entry.id),
        hidden: !!entry.hidden,
        unavailable: !!entry.unavailable,
        name: String(entry.name || entry.id),
        path: String(entry.path || ''),
        sessions: [],
      });
    }

    for (const session of orderedSessions(sessions)) {
      const id = repositoryKey(session);
      if (hidden.has(id) && !showHiddenSessions) continue;
      const group = groups.get(id) || { id: id, hidden: hidden.has(id), name: repositoryName(session), path: '', sessions: [] };
      if (!group.path) group.path = String(session.working_dir || session.workingDir || '');
      group.sessions.push(session);
      groups.set(id, group);
    }

    return Array.from(groups.values()).sort(function(left, right) {
      return left.name.localeCompare(right.name);
    });
  }

  /** Redraws the list. The focused button is found again by its row and its place in it. */
  function renderRepositoryList(sessions, selectedSessionId, selectedRepositoryId, repositories) {
    if (!repositoryList) return;
    const focused = repositoryList.contains(document.activeElement) ? document.activeElement : null;
    const row = focused && focused.closest('[data-row]');
    const place = row && Array.from(row.querySelectorAll('button')).indexOf(focused);
    drawRepositoryList(sessions, selectedSessionId, selectedRepositoryId, repositories);
    if (!row) return;
    const next = Array.from(repositoryList.querySelectorAll('[data-row]')).find(function(other) { return other.dataset.row === row.dataset.row; });
    const button = next && next.querySelectorAll('button')[place];
    if (button) button.focus({ preventScroll: true });
  }

  function drawRepositoryList(sessions, selectedSessionId, selectedRepositoryId, repositories) {
    lastSessions = sessions || [];
    if (Array.isArray(repositories)) {
      const previous = new Map(lastRepositories.map(function(entry) { return [String(entry.id), entry]; }));
      lastRepositories = repositories.map(function(entry) {
        const old = previous.get(String(entry.id));
        return Object.assign({}, entry, {
          unavailable: entry.unavailable === undefined ? !!(old && old.unavailable) : entry.unavailable,
        });
      });
    }
    repositoryList.replaceChildren();
    const visibility = document.createElement('button');
    visibility.type = 'button';
    visibility.className = 'repository-visibility';
    visibility.textContent = showHiddenSessions ? 'Hide other projects' : 'Show other projects';
    visibility.title = 'Projects you removed from the sidebar, and projects whose folder was moved or deleted';
    visibility.setAttribute('aria-pressed', showHiddenSessions ? 'true' : 'false');
    visibility.addEventListener('click', function() {
      showHiddenSessions = !showHiddenSessions;
      renderRepositoryList(lastSessions, currentSessionId, currentRepositoryId);
    });
    repositoryList.appendChild(visibility);
    const groups = collectGroups(lastSessions, lastRepositories);

    if (groups.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'repository-empty';
      empty.textContent = 'Start a chat to add a repository.';
      repositoryList.appendChild(empty);
      repositoryList.appendChild(addRepositoryButton());
      return;
    }

    for (const group of groups) {
      const section = document.createElement('section');
      section.className = 'repository-group';
      if (group.hidden) section.classList.add('hidden-repository');
      if (group.unavailable) section.classList.add('unavailable-repository');
      if (group.id === selectedRepositoryId) section.classList.add('active');
      const expanded = isExpanded(group.id);
      if (!expanded) section.classList.add('collapsed');

      const header = document.createElement('div');
      header.className = 'repository-header';
      header.dataset.row = 'repository ' + group.id;

      const toggle = document.createElement('button');
      toggle.className = 'repository-toggle';
      toggle.type = 'button';
      toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
      toggle.title = expanded ? 'Collapse ' + group.name : 'Expand ' + group.name;
      toggle.setAttribute('aria-label', toggle.title);
      toggle.textContent = expanded ? '\u25BE' : '\u25B8';
      toggle.addEventListener('click', function(event) {
        event.stopPropagation();
        setExpanded(group.id, !isExpanded(group.id));
        renderRepositoryList(sessions, selectedSessionId, selectedRepositoryId);
      });

      const selectRepository = document.createElement('button');
      selectRepository.className = 'repository-select';
      selectRepository.type = 'button';
      selectRepository.title = group.name;
      if (group.unavailable) selectRepository.title = 'Folder not found: ' + group.path;
      const repository = lastRepositories.find(function(entry) { return String(entry.id) === group.id; });
      selectRepository.textContent = group.name + ' (' +
        Math.max(group.sessions.length, Number(repository && repository.session_count || 0)) + ')' +
        (group.unavailable ? ' \u00B7 folder not found' : '');
      selectRepository.addEventListener('click', function() {
        setExpanded(group.id, !isExpanded(group.id));
        renderRepositoryList(sessions, selectedSessionId, selectedRepositoryId);
      });

      const busySessions = group.sessions.filter(function(session) {
        return activeSessionIds.has(session.id);
      });
      if (busySessions.length > 0) {
        section.classList.add('busy');
      }

      const newSession = document.createElement('button');
      newSession.className = 'repository-new-session';
      newSession.type = 'button';
      newSession.title = group.unavailable ? 'Folder not found: ' + group.path : 'Start a TARS session in ' + group.name;
      newSession.setAttribute('aria-label', newSession.title);
      newSession.textContent = '+';
      newSession.disabled = group.unavailable;
      newSession.addEventListener('click', function(event) {
        event.stopPropagation();
        setExpanded(group.id, true);
        tarsApi.postMessage({ type: 'newSessionMenu', repositoryId: group.id, repositoryPath: group.path });
      });

      const removeRepository = document.createElement('button');
      removeRepository.className = 'repository-remove repository-dismiss';
      removeRepository.type = 'button';
      removeRepository.title = 'Remove ' + group.name + ' from the sidebar';
      removeRepository.setAttribute('aria-label', removeRepository.title);
      removeRepository.textContent = '\u2715';
      removeRepository.addEventListener('click', function(event) {
        event.stopPropagation();
        tarsApi.postMessage({ type: 'setRepositoryHidden', repositoryId: group.id, name: group.name, hidden: true });
      });

      header.appendChild(toggle);
      header.appendChild(selectRepository);
      if (busySessions.length > 0 && !expanded) {
        header.appendChild(activityDot(busySessions.length + ' running turn(s) in ' + group.name));
      }
      const openPullRequests = pullRequestCounts[group.id];
      if (openPullRequests) {
        const badge = document.createElement('span');
        badge.className = 'repository-pull-requests';
        badge.textContent = openPullRequests;
        badge.title = openPullRequests + ' open pull request(s) in ' + group.name;
        header.appendChild(badge);
      }
      header.appendChild(newSession);
      if (group.hidden) {
        const restore = document.createElement('button');
        restore.className = 'repository-remove repository-dismiss';
        restore.type = 'button';
        restore.title = 'Restore ' + group.name + ' to sidebar';
        restore.setAttribute('aria-label', restore.title);
        restore.textContent = '\u21BA';
        restore.addEventListener('click', function(event) {
          event.stopPropagation();
          tarsApi.postMessage({ type: 'setRepositoryHidden', repositoryId: group.id, hidden: false });
        });
        header.appendChild(restore);
      } else header.appendChild(removeRepository);
      const deleteRepository = document.createElement('button');
      deleteRepository.className = 'repository-remove';
      deleteRepository.type = 'button';
      deleteRepository.title = 'Permanently delete ' + group.name + ' and all its TARS sessions';
      deleteRepository.setAttribute('aria-label', deleteRepository.title);
      deleteRepository.textContent = '\uD83D\uDDD1';
      deleteRepository.addEventListener('click', function(event) {
        event.stopPropagation();
        tarsApi.postMessage({ type: 'deleteRepository', repositoryId: group.id, name: group.name });
      });
      header.appendChild(deleteRepository);
      section.appendChild(header);

      const sessionList = document.createElement('div');
      sessionList.className = 'repository-sessions';
      for (const session of group.sessions) {
        const title = session.title || 'Untitled';
        const row = document.createElement('div');
        row.className = 'repository-session-row';
        row.dataset.row = 'session ' + session.id;
        if (session.id === selectedSessionId) row.classList.add('active');
        const busy = activeSessionIds.has(session.id);
        if (busy) row.classList.add('busy');

        const button = document.createElement('button');
        button.className = 'repository-session';
        button.type = 'button';
        button.title = busy ? title + ' (turn running)' : title;
        button.textContent = title;
        button.addEventListener('click', function() {
          setExpanded(group.id, true);
          selectSession(session.id);
        });

        const rename = document.createElement('button');
        rename.className = 'repository-session-action';
        rename.type = 'button';
        rename.title = 'Rename ' + title;
        rename.setAttribute('aria-label', rename.title);
        rename.textContent = '\u270E';
        rename.addEventListener('click', function(event) {
          event.stopPropagation();
          tarsApi.postMessage({
            type: 'requestRenameSession',
            sessionId: session.id,
            currentTitle: title,
          });
        });

        const copyId = document.createElement('button');
        copyId.className = 'repository-session-action';
        copyId.type = 'button';
        copyId.title = 'Copy session ID for ' + title;
        copyId.setAttribute('aria-label', copyId.title);
        copyId.textContent = '\u29C9';
        copyId.addEventListener('click', function(event) {
          event.stopPropagation();
          tarsApi.postMessage({ type: 'copySessionId', sessionId: session.id });
          copyId.textContent = '\u2713';
          copyId.classList.add('copied');
          setTimeout(function() {
            copyId.textContent = '\u29C9';
            copyId.classList.remove('copied');
          }, 900);
        });

        const remove = document.createElement('button');
        remove.className = 'repository-session-action danger';
        remove.type = 'button';
        remove.title = 'Delete ' + title;
        remove.setAttribute('aria-label', remove.title);
        remove.textContent = '\uD83D\uDDD1';
        remove.addEventListener('click', function(event) {
          event.stopPropagation();
          forgetPendingSession(session.id);
          tarsApi.postMessage({ type: 'deleteSession', sessionId: session.id, title: title });
        });

        row.appendChild(button);
        if (busy) row.appendChild(activityDot('Turn running in ' + title));
        row.appendChild(rename);
        row.appendChild(copyId);
        row.appendChild(remove);
        sessionList.appendChild(row);
      }
      section.appendChild(sessionList);
      if (repositoryHasMoreSessions(group)) {
        const loadMore = document.createElement('button');
        loadMore.className = 'repository-load-more';
        loadMore.type = 'button';
        loadMore.textContent = 'Load more';
        loadMore.addEventListener('click', function() {
          loadMore.disabled = true;
          loadMore.textContent = 'Loading…';
          tarsApi.postMessage({
            type: 'loadMoreSessions',
            repositoryId: group.id,
            offset: group.sessions.filter(function(session) {
              return !pendingSessions.has(String(session.id));
            }).length,
          });
        });
        section.appendChild(loadMore);
      }
      repositoryList.appendChild(section);
    }

    repositoryList.appendChild(addRepositoryButton());
  }

  function handleLoadSession(message) {
    currentSessionId = String(message.sessionId || '');
    currentRepositoryId = String(message.repositoryId || message.workingDir || '');
    if (message.newSession === true) {
      rememberPendingSession(currentSessionId, message.workingDir, message.repositoryId);
    }
    const incoming = message.loading === true && (!Array.isArray(message.sessions) || !message.sessions.length)
      ? lastSessions : message.sessions;
    const sessions = withPendingSessions(withLoadedSessions(incoming));
    if (currentSessionId && !sessions.some(function(session) { return session.id === currentSessionId; })) {
      sessions.unshift({
        id: currentSessionId,
        title: 'Current chat',
        updated_at: '',
        working_dir: message.workingDir || '',
        repository_id: message.repositoryId || '',
      });
    }
    renderRepositoryList(sessions, currentSessionId, currentRepositoryId, message.repositories);
  }

  window.addEventListener('message', function(event) {
    const message = event.data || {};
    if (message.type === 'backendContext') {
      if (applyBackend(message.backendEnvironment, message.backendScope)) {
        renderRepositoryList([], '', '', []);
      }
      return;
    }
    if (message.backendScope && message.backendScope !== currentScope) return;
    if (message.type === 'loadMoreFailed') {
      renderRepositoryList(lastSessions, currentSessionId, currentRepositoryId);
      return;
    }
    if (message.type === 'repositoryPullRequestCounts') {
      pullRequestCounts = message.counts || {};
      renderRepositoryList(lastSessions, currentSessionId, currentRepositoryId);
      return;
    }
    if (message.type === 'sessionActivity') {
      const incoming = Array.isArray(message.activeSessionIds) ? message.activeSessionIds : [];
      activeSessionIds.clear();
      for (const id of incoming) activeSessionIds.add(String(id));
      renderRepositoryList(lastSessions, currentSessionId, currentRepositoryId);
      return;
    }
    if (message.type === 'loadSession') {
      handleLoadSession(message);
    } else if (message.type === 'updateSessions') {
      renderRepositoryList(withPendingSessions(withLoadedSessions(message.sessions)), currentSessionId, currentRepositoryId, message.repositories);
    } else if (message.type === 'sessionDeleted') {
      const sessionId = String(message.sessionId || '');
      if (!sessionId) return;
      for (const [repositoryId, sessions] of loadedSessionsByRepository) {
        const remaining = sessions.filter(function(session) { return String(session.id) !== sessionId; });
        if (remaining.length === 0) loadedSessionsByRepository.delete(repositoryId);
        else loadedSessionsByRepository.set(repositoryId, remaining);
      }
      lastSessions = lastSessions.filter(function(session) { return String(session.id) !== sessionId; });
      renderRepositoryList(withPendingSessions(withLoadedSessions(lastSessions)), currentSessionId, currentRepositoryId);
    } else if (message.type === 'repositoryDeleted') {
      const repositoryId = String(message.repositoryId || '');
      const ids = new Set(Array.isArray(message.sessionIds) ? message.sessionIds.map(String) : []);
      toggledRepositories.delete(repositoryId);
      loadedSessionsByRepository.delete(repositoryId);
      moreSessionsByRepository.delete(repositoryId);
      for (const [id, session] of pendingSessions) {
        if (ids.has(id) || repositoryKey(session) === repositoryId) pendingSessions.delete(id);
      }
      lastSessions = lastSessions.filter(function(session) { return !ids.has(String(session.id)) && repositoryKey(session) !== repositoryId; });
      lastRepositories = lastRepositories.filter(function(repository) { return String(repository.id) !== repositoryId; });
      if (currentRepositoryId === repositoryId) {
        currentRepositoryId = '';
        currentSessionId = '';
      }
      renderRepositoryList(withPendingSessions(withLoadedSessions(lastSessions)), currentSessionId, currentRepositoryId);
    } else if (message.type === 'appendSessions') {
      if (message.backendScope !== currentScope) return;
      const repositoryId = String(message.repositoryId || '');
      const additions = Array.isArray(message.sessions) ? message.sessions : [];
      const existing = loadedSessionsByRepository.get(repositoryId) || [];
      const known = new Set(existing.map(function(session) { return String(session.id); }));
      for (const session of additions) {
        if (!known.has(String(session.id))) existing.push(session);
      }
      loadedSessionsByRepository.set(repositoryId, existing);
      moreSessionsByRepository.set(repositoryId, message.hasMore === true);
      renderRepositoryList(withPendingSessions(withLoadedSessions(lastSessions)), currentSessionId, currentRepositoryId);
    }
  });
})();
