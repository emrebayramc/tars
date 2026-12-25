(function() {
  const vscodeApi = window.TARS_WEBVIEW_API;
  const bar = document.getElementById('repositoryBar');
  const label = document.getElementById('repositoryBarLabel');
  const pullRequests = document.getElementById('repositoryPullRequests');
  const openFileButton = document.getElementById('repositoryOpenFileBtn');
  const terminalButton = document.getElementById('repositoryTerminalBtn');
  let currentSessionId = '';
  let currentWorkingDir = '';
  let activeReviewSessionId = '';
  let activeReviewNumber = 0;
  let reviewActionSessionId = '';
  let reviewActionNumber = 0;

  function basename(value) {
    const parts = String(value || '').split(/[\\/]/).filter(Boolean);
    return parts[parts.length - 1] || '';
  }

  function workingDirForSession(sessions, sessionId, fallbackWorkingDir) {
    for (const session of sessions || []) {
      if (session && session.id === sessionId) {
        const fromSession = String(session.working_dir || session.workingDir || '').trim();
        if (fromSession) return fromSession;
      }
    }
    return String(fallbackWorkingDir || '').trim();
  }

  function pruneForeignReviewActions() {
    Array.prototype.forEach.call(document.querySelectorAll('.pr-review-actions'), function(card) {
      if (card.dataset.sessionId !== currentSessionId) card.remove();
    });
    if (reviewActionSessionId && reviewActionSessionId !== currentSessionId) {
      reviewActionSessionId = '';
      reviewActionNumber = 0;
    }
  }

  function render(sessionId, sessions, fallbackWorkingDir) {
    if (!bar || !label) return;
    currentSessionId = String(sessionId || '');
    currentWorkingDir = workingDirForSession(sessions, currentSessionId, fallbackWorkingDir);
    if (activeReviewSessionId && activeReviewSessionId !== currentSessionId) {
      activeReviewSessionId = '';
      activeReviewNumber = 0;
    }
    pruneForeignReviewActions();
    const name = basename(currentWorkingDir);
    if (!currentSessionId || !name) {
      bar.removeAttribute('data-visible');
      label.textContent = '';
      if (pullRequests) pullRequests.innerHTML = '';
      return;
    }
    label.textContent = 'On ' + name;
    bar.setAttribute('data-visible', 'true');
    if (vscodeApi) {
      vscodeApi.postMessage({ type: 'listRepositoryPullRequests', sessionId: currentSessionId });
    }
  }

  function renderPullRequests(sessionId, items, error) {
    if (!pullRequests || String(sessionId || '') !== currentSessionId) return;
    pullRequests.innerHTML = '';
    pullRequests.title = error ? String(error) : '';
    (items || []).forEach(function(item) {
      var row = document.createElement('span');
      row.className = 'repository-pr';
      var number = document.createElement('span');
      number.textContent = '#' + String(item.number || '');
      var review = document.createElement('button');
      review.type = 'button';
      review.className = 'repository-pr-review';
      review.textContent = '\uD83D\uDC41';
      review.title = 'Review pull request #' + String(item.number || '');
      review.setAttribute('aria-label', review.title);
      review.addEventListener('click', function() {
        review.disabled = true;
        vscodeApi.postMessage({
          type: 'startPullRequestReview',
          sessionId: currentSessionId,
          pullRequestNumber: item.number,
        });
      });
      row.appendChild(number);
      row.appendChild(review);
      pullRequests.appendChild(row);
    });
  }

  function renderReviewActions(sessionId, pullRequestNumber) {
    if (String(sessionId || '') !== currentSessionId) return;
    var log = document.getElementById('log');
    // Redrawing the session removes the card, so look for the card itself.
    if (!log || log.querySelector('.pr-review-actions')) return;
    reviewActionSessionId = String(sessionId || '');
    reviewActionNumber = Number(pullRequestNumber || 0);
    var card = document.createElement('div');
    card.className = 'pr-review-actions';
    card.dataset.sessionId = reviewActionSessionId;
    var title = document.createElement('div');
    title.className = 'pr-review-actions-title';
    title.textContent = 'Review complete for #' + String(reviewActionNumber);
    var buttons = document.createElement('div');
    buttons.className = 'pr-review-actions-buttons';
    [
      ['fix', 'Fix'],
      ['submit', 'Submit Review Comments to PR'],
      ['do_nothing', 'Do Nothing'],
    ].forEach(function(action) {
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'pr-review-action';
      button.textContent = action[1];
      button.addEventListener('click', function() {
        Array.prototype.forEach.call(card.querySelectorAll('button'), function(item) {
          item.disabled = true;
        });
        vscodeApi.postMessage({
          type: 'pullRequestReviewAction',
          sessionId: reviewActionSessionId,
          action: action[0],
        });
      });
      buttons.appendChild(button);
    });
    card.appendChild(title);
    card.appendChild(buttons);
    log.appendChild(card);
    log.scrollTop = log.scrollHeight;
  }

  function removeReviewActions(sessionId) {
    Array.prototype.forEach.call(document.querySelectorAll('.pr-review-actions'), function(card) {
      if (card.dataset.sessionId === String(sessionId || '')) card.remove();
    });
    if (reviewActionSessionId === String(sessionId || '')) {
      reviewActionSessionId = '';
      reviewActionNumber = 0;
    }
  }

  if (openFileButton) {
    openFileButton.addEventListener('click', function() {
      if (!vscodeApi || !currentSessionId) return;
      vscodeApi.postMessage({ type: 'openRepositoryFile', sessionId: currentSessionId });
    });
  }

  if (terminalButton) {
    terminalButton.addEventListener('click', function() {
      if (!vscodeApi || !currentSessionId) return;
      vscodeApi.postMessage({ type: 'showRepositoryTerminal', sessionId: currentSessionId });
    });
  }

  window.addEventListener('message', function(event) {
    const message = event.data || {};
    if (message.type === 'loadSession') {
      render(message.sessionId || '', message.sessions || [], message.workingDir || '');
    } else if (message.type === 'updateSessions') {
      if (!currentSessionId) return;
      const sessions = message.sessions || [];
      if (workingDirForSession(sessions, currentSessionId, currentWorkingDir) === currentWorkingDir) return;
      render(currentSessionId, sessions, currentWorkingDir);
    } else if (message.type === 'repositoryPullRequests') {
      renderPullRequests(message.sessionId || '', message.pullRequests || [], message.error || '');
    } else if (message.type === 'pullRequestReviewStarted') {
      if (String(message.sessionId || '') !== currentSessionId) return;
      activeReviewSessionId = currentSessionId;
      activeReviewNumber = Number(message.pullRequestNumber || 0);
    } else if (
      message.type === 'pullRequestReviewStartEnded'
      && String(message.sessionId || '') === currentSessionId
      && pullRequests
    ) {
      Array.prototype.forEach.call(pullRequests.querySelectorAll('button'), function(button) {
        button.disabled = false;
      });
    } else if (message.type === 'pullRequestReviewCompleted') {
      if (String(message.sessionId || '') !== currentSessionId) return;
      activeReviewSessionId = currentSessionId;
      activeReviewNumber = Number(message.pullRequestNumber || 0);
      renderReviewActions(currentSessionId, message.pullRequestNumber || 0);
    } else if (message.type === 'pullRequestReviewActionAccepted') {
      removeReviewActions(message.sessionId || '');
      if (activeReviewSessionId === String(message.sessionId || '')) {
        activeReviewSessionId = '';
        activeReviewNumber = 0;
      }
    } else if (
      message.type === 'chatResult'
      && activeReviewSessionId
      && String(message.sessionId || '') === activeReviewSessionId
      && !(message.questions && message.questions.length)
      && message.approval !== 'tool'
      && message.approval !== 'plan'
    ) {
      renderReviewActions(activeReviewSessionId, activeReviewNumber);
      vscodeApi.postMessage({
        type: 'markPullRequestReviewCompleted',
        sessionId: activeReviewSessionId,
      });
    }
  });
})();
