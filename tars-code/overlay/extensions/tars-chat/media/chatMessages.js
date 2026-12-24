// The server records a typed approval in history as this internal command.
var APPROVAL_DECISIONS = { tool: 'Approved', tool_cancel: 'Cancelled', plan: 'Plan approved', plan_cancel: 'Plan rejected' };
function approvalDecisionText(content) {
  var match = /^\[\[TARS_APPROVAL_COMMAND:([a-z_]+)\]\]/.exec(content);
  return match && APPROVAL_DECISIONS[match[1]];
}

function showToolAvailabilityNotice(notice, turnId, live) {
  if (!notice || notice.type !== 'tars.tool_availability.v1' || notice.status !== 'unavailable'
      || typeof notice.user_message !== 'string' || turnId == null) return;
  if (live) {
    var users = log.querySelectorAll('.msg.user');
    var latest = users.length ? users[users.length - 1] : null;
    if (!latest || latest.dataset.turnId !== String(turnId)) return;
  }
  var messages = log.querySelectorAll('.msg[data-turn-id]');
  var anchor = null;
  for (var mi = 0; mi < messages.length; mi++) {
    if (messages[mi].dataset.turnId === String(turnId)) anchor = messages[mi];
  }
  if (!anchor) return;
  var key = JSON.stringify([turnId, notice.tool, notice.reason]);
  var existing = log.querySelectorAll('[data-tool-notice]');
  for (var i = 0; i < existing.length; i++) {
    if (existing[i].getAttribute('data-tool-notice') === key) return;
  }
  var row = document.createElement('div');
  row.className = 'tool-availability-notice';
  row.setAttribute('data-tool-notice', key);
  row.setAttribute('role', 'alert');
  row.style.borderLeft = '3px solid var(--vscode-editorWarning-foreground)';
  row.style.padding = '8px 12px';
  row.style.margin = '8px 0';
  row.textContent = notice.user_message;
  anchor.insertAdjacentElement('afterend', row);
  scrollToBottom();
}

window.addEventListener('message', function(e) {
  const m = e.data;
  if (!m) return;
  if (m.backendScope && m.backendScope !== window.TARS_CHAT_BACKEND_SCOPE) return;

  if (m.type === 'streamPing') {
    markLiveTurnActivity();
    return;
  }

  if (m.type === 'serverLoad') {
    markLiveTurnActivity();
    var n = m.activeAgentTurns != null ? Number(m.activeAgentTurns) : 0;
    var txt = n <= 0
      ? 'Backend: responsive (idle)'
      : (n === 1
          ? 'Backend: responsive — 1 agent turn running (this session or another)'
          : 'Backend: responsive — ' + n + ' agent turn(s) on this process (shared)');
    if (!serverLoadHintEl) {
      serverLoadHintEl = document.createElement('div');
      serverLoadHintEl.className = 'server-load-hint';
    }
    serverLoadHintEl.textContent = txt;
    if (progressBlock) {
      if (serverLoadHintEl.parentNode !== progressBlock) {
        progressBlock.insertBefore(serverLoadHintEl, progressBlock.firstChild);
      }
    } else if (thinking && thinking.parentNode) {
      thinking.parentNode.insertBefore(serverLoadHintEl, thinking);
    }
    return;
  }

  if (m.type === 'streamConnecting') {
    if (thinking) {
      thinking.textContent = 'Connecting to server\u2026';
    }
    return;
  }

  if (m.type === 'chatSessionBound') {
    bindPendingQueue(m.sessionId, m.queueOriginId);
    return;
  }

  if (m.type === 'queuedMessageAccepted') {
    bindPendingQueue(m.sessionId, m.queueOriginId);
    acknowledgeQueuedMessage(m.sessionId, m.queuedMessageId);
    return;
  }

  if (m.type === 'sessionIdCopied') {
    if (sessionIdBar) {
      sessionIdBar.classList.add('copy-flash');
      setTimeout(function() { sessionIdBar.classList.remove('copy-flash'); }, 600);
    }
    return;
  }

  if (m.type === 'backendStatus') {
    var wasOffline = banner.style.display !== 'none';
    banner.style.display = m.online ? 'none' : 'flex';
    if (!m.online && m.lastSessionId) {
      offlineSessionIdHint = m.lastSessionId;
      updateSessionIdDisplay();
    }
    if (m.online) {
      offlineSessionIdHint = null;
    }
    if (!m.online && !wasOffline) {
      var retryInterval = setInterval(function() {
        if (banner.style.display === 'none') { clearInterval(retryInterval); return; }
        vsc.postMessage({ type: 'checkHealth' });
      }, 5000);
    }
  }

  if (m.type === 'loadSession') {
    offlineSessionIdHint = null;
    var loadedId = m.sessionId;
    var loadedTitle = 'Untitled';
    var sessions = m.sessions || [];
    for (var si2 = 0; si2 < sessions.length; si2++) {
      if (sessions[si2].id === loadedId) {
        loadedTitle = sessions[si2].title || 'Untitled';
        break;
      }
    }

    reconcileQueueOnLoad(m);
    addTab(loadedId, loadedTitle);
    backendSessionId = loadedId;

    // Background reload (watch stream, turn completion): don't steal tab focus.
    // Instead mark the tab with a notification dot so the user knows it updated.
    if (m.background && activeTabId && activeTabId !== loadedId) {
      window.TARS_TAB_CACHE_DIAGNOSTICS.replaceWithStale(tabCache, loadedId, 'background loadSession update', vsc.postMessage.bind(vsc)); // force fresh render when user switches to it
      for (var bgi = 0; bgi < openTabs.length; bgi++) {
        if (openTabs[bgi].id === loadedId) { openTabs[bgi].hasUpdate = true; break; }
      }
      rebuildSessionDropdown(sessions, activeTabId);
      renderTabBar();
      return;
    }
    // Preserve streamed active-turn content during background refreshes, but hydrate a newly opened blank panel from persisted history.
    var liveStream = m.liveStream || null;
    var pendingState = typeof m.pending === 'string' ? m.pending : null;
    if (liveTurnWatchdog) {
      liveTurnWatchdog.updateLiveTurnState({
        pending: pendingState,
        turnActive: m.turnActive === true,
        hasLiveStream: !!liveStream,
      });
    }
    if (busy && !pendingState && m.turnActive !== true && !liveStream) {
      setBusy(false);
    }
    var hasLiveRestore = !!(
      liveStream &&
      (
        (liveStream.progress_lines && liveStream.progress_lines.length) ||
        liveStream.streaming_text ||
        (liveStream.commentary_messages && liveStream.commentary_messages.length)
      )
    );
    var history = m.history || [];
    var commentaryByTurn = window.TARS_COMMENTARY.byTurn(m.turns);
    var hasTerminalAssistant = history.length > 0 && history[history.length - 1].role === 'assistant';
    if (!m.reconcileTranscript && window.TARS_SESSION_LOAD_REFRESH.shouldPreserveExistingActiveTurnContent(m.background, m.turnActive, activeTabId === loadedId, hasLiveRestore, hasTerminalAssistant, log.children.length > 0)) {
      return;
    }
    // Never wipe existing chat content with an empty/failed state fetch.
    // This prevents backend hiccups from destroying the displayed history.
    if (!history.length && !loadedId && log.children.length > 0) {
      return;
    }

    // The extension posts an empty "loading" echo before it fetches. Blanking the view for a
    // session already painted here is what made switching look like a full reload.
    if (m.loading === true && !history.length && loadedId && loadedId === activeTabId && log.children.length > 0) {
      rebuildSessionDropdown(sessions, loadedId);
      renderTabBar();
      return;
    }

    // Tab restored from the local cache and the server agrees on what it holds: the DOM is
    // already correct, so re-rendering it would only cause a flash and lose scroll position.
    if (
      restoredFromCacheId === loadedId &&
      loadedId === activeTabId &&
      history.length === renderedHistoryLength &&
      !!renderedHistoryFingerprint &&
      m.historyFingerprint === renderedHistoryFingerprint &&
      !hasLiveRestore &&
      m.turnActive !== true &&
      !pendingState
    ) {
      restoredFromCacheId = null;
      if (statusWidgets.renderSessionSideWidgets) {
        statusWidgets.renderSessionSideWidgets(
          m.taskList || [],
          m.contextInspector || { records: [] },
          m.skills || { active: [], available: [] },
          false,
          m.usage || null,
        );
      }
      if (statusWidgets.renderActiveModelWidget) statusWidgets.renderActiveModelWidget(m.activeModel || null);
      rebuildSessionDropdown(sessions, loadedId);
      renderTabBar();
      return;
    }
    restoredFromCacheId = null;

    var prevActiveTabId = activeTabId;
    activeTabId = loadedId;

    log.innerHTML = '';
    thinking = null;
    progressBlock = null;
    streamingBubble = null;
    streamingText = '';
    if (reasoningStreamEl) { reasoningStreamEl.remove(); reasoningStreamEl = null; }
    reasoningStreamText = '';
    setBusy(m.loading === true);
    var nextContextInspector = m.contextInspector || (m.liveStream && m.liveStream.context_inspector) || { records: [] };
    var nextSkills = m.skills || (m.liveStream && m.liveStream.skills) || { active: [], available: [] };
    var nextActiveModel = m.activeModel || (m.liveStream && m.liveStream.active_model) || null;
    var nextUsage = m.usage || (m.liveStream && m.liveStream.usage) || null;
    // `preserveExisting` is only valid when the loaded session is the SAME as the
    // previous active tab (background refresh / loading echo for the same session
    // shouldn't wipe widgets if the new payload happens to be empty). An explicit
    // session switch (loadedId !== prevActiveTabId) MUST force a clean re-render,
    // otherwise the previous session's tasks/context bleed through into the new
    // session's view (user complaint, 2026-05-23 screenshot).
    var isSessionSwitch = !!loadedId && !!prevActiveTabId && loadedId !== prevActiveTabId;
    var preserveExisting = (m.loading === true || m.background === true) && !isSessionSwitch;
    if (statusWidgets.renderSessionSideWidgets) statusWidgets.renderSessionSideWidgets(m.taskList || [], nextContextInspector, nextSkills, preserveExisting, nextUsage);
    if (statusWidgets.renderActiveModelWidget) statusWidgets.renderActiveModelWidget(nextActiveModel);
    rebuildSessionDropdown(sessions, loadedId);
    if (!history.length) {
      var empty = document.createElement('div');
      empty.className = m.loading ? 'msg assistant thinking' : 'empty-state';
      empty.innerHTML = m.loading ? 'Loading session\u2026' : '<div class="es-icon">&#9672;</div><div class="es-title">TARS</div><div class="es-hint">Ask me to inspect, edit, or run anything in your project.<br>Press <kbd>Cmd+L</kbd> to focus here anytime.</div>';
      log.appendChild(empty); if (m.loading) thinking = empty;
    }
    if (history.length) {
      var liveQuestionIndex = pendingQuestionIndex(history);
      var lastAssistantIndex = -1;
      for (var index = history.length - 1; index >= 0; index--) {
        if (history[index].role === 'assistant') { lastAssistantIndex = index; break; }
      }
      history.forEach(function(msg, msgIndex) {
        var tid = msg.turn_id != null ? msg.turn_id : null;
        var turnUid = msg.turn_uid || null;
        if (msg.role === 'user') {
          var ut = msg.content.trim().toLowerCase();
          if (ut === 'build' || ut === 'cancel') return;
          addMsg('user', approvalDecisionText(msg.content) || msg.content, tid, turnUid);
          window.TARS_COMMENTARY.restoreForUser(commentaryByTurn, msg);
          return;
        }
        if (msg.role !== 'assistant') return;
        window.TARS_COMMENTARY.restoreUnplaced(commentaryByTurn[tid]);
        // The backend keeps the options as structured extras alongside a markdown rendering of
        // them in `content`. Rebuild the card so replayed turns stay clickable instead of
        // degrading to a bullet list.
        var extras = msg.extras || {};
        (extras.tool_availability || []).forEach(function(notice) {
          showToolAvailabilityNotice(notice, tid);
        });
        var questions = extras.questions;
        if (questions && questions.length) {
          var bubble = addMsg('assistant', extras.questions_preamble || '', tid, turnUid);
          var answers = extras.question_answers;
          var settled = (answers && answers.length)
            ? answers
            : (msgIndex === liveQuestionIndex ? null : []);
          renderQuestionCard(bubble, questions, settled);
          showDeliveryProgress(bubble, extras.delivery_assessment);
          return;
        }
        var work = extras.selected_work;
        var tree = m.objectiveTree;
        var active = work && tree && (tree.nodes || []).find(function(node) {
          return node.id === work.node_id && node.status === 'in_progress'
            && node.description === work.text;
        });
        if (msgIndex !== lastAssistantIndex || (tree && work && (
            tree.root_id !== work.root_id || tree.active_node_id !== work.node_id
            || !active
        ))) work = null;
        var assistant = addMsg('assistant', msg.content, tid, turnUid, extras.next_action, work, extras.approval);
        showDeliveryProgress(assistant, extras.delivery_assessment);
      });
    }
    renderedHistoryLength = history.length;
    renderedHistoryFingerprint = m.historyFingerprint || '';
    var evRounds = m.turnEvidenceRounds || [];
    var turns = m.turns || [];
    turns.forEach(function(turn) {
      ((turn.extras || {}).tool_availability || []).forEach(function(notice) {
        showToolAvailabilityNotice(notice, turn.turn_id);
      });
    });
    var lastTurn = turns.length ? turns[turns.length - 1] : null;
    if (lastTurn && lastTurn.status !== 'completed') window.TARS_COMMENTARY.restoreUnplaced(commentaryByTurn[lastTurn.turn_id]);
    if (lastTurn && lastTurn.status === 'pending') {
      showDeliveryProgress(log, (lastTurn.extras || {}).delivery_assessment);
    }
    if (evRounds.length) {
      var wrap = document.createElement('details');
      wrap.className = 'turn-evidence';
      wrap.open = true;
      var sum = document.createElement('summary');
      sum.textContent = 'Saved tool output (' + evRounds.length + ' rounds — survives interrupt/reload)';
      wrap.appendChild(sum);
      for (var ei = 0; ei < evRounds.length; ei++) {
        var r = evRounds[ei];
        var h = document.createElement('div');
        h.className = 'turn-evidence-round';
        var lab = document.createElement('div');
        lab.className = 'turn-evidence-label';
        lab.textContent = 'Iteration ' + (r.iteration != null ? r.iteration : '?');
        var pre = document.createElement('pre');
        pre.className = 'turn-evidence-pre';
        var body = (r.output_excerpt || r.summary || '');
        pre.textContent = body.length > 120000 ? body.slice(0, 120000) + '\n…' : body;
        h.appendChild(lab);
        h.appendChild(pre);
        wrap.appendChild(h);
      }
      log.appendChild(wrap);
    }
    var lastHistMsg = history.length ? history[history.length - 1] : null;
    var turnActive = m.turnActive === true;
    if (turnActive && hasLiveRestore) {
      restoreLiveStream(liveStream);
    }
    if (lastHistMsg && lastHistMsg.role === 'user' && evRounds.length > 0) {
      if (turnActive) {
        if (!hasLiveRestore) {
          thinking = addMsg('assistant thinking', 'Working\u2026 ' + evRounds.length + ' iteration' + (evRounds.length === 1 ? '' : 's') + ' complete, still in progress');
          setBusy(true);
        }
      } else {
        addInterruptedTurnHint(lastTurn);
      }
    } else if (!turnActive && lastTurn && lastTurn.status === 'interrupted') {
      addInterruptedTurnHint(lastTurn);
    }
    userAtBottom = true;
    scrollToBottom();
    if (pendingComposerFocusSessionId === loadedId) {
      pendingComposerFocusSessionId = null;
      inp.focus();
    } else if (pendingComposerFocusForNewSession && !m.background) {
      pendingComposerFocusForNewSession = false;
      inp.focus();
    }
    renderTabBar();
    renderQueue();
  }

  if (m.type === 'updateSessions') {
    var uSessions = m.sessions || [];
    for (var usi = 0; usi < uSessions.length; usi++) {
      for (var oti = 0; oti < openTabs.length; oti++) {
        if (openTabs[oti].id === uSessions[usi].id) {
          openTabs[oti].title = uSessions[usi].title || openTabs[oti].title;
        }
      }
    }
    rebuildSessionDropdown(uSessions, m.sessionId);
    renderTabBar();
  }

  if (m.type === 'taskUpdate') {
    var taskSessionId = m.sessionId || backendSessionId;
    if (taskSessionId && activeTabId && taskSessionId !== activeTabId) {
      window.TARS_TAB_CACHE_DIAGNOSTICS.invalidate(tabCache, taskSessionId, 'task update', vsc.postMessage.bind(vsc));
      return;
    }
    if (statusWidgets.renderTaskWidget) statusWidgets.renderTaskWidget(m.tasks || []);
    return;
  }

  if (m.type === 'contextUpdate') {
    var contextSessionId = m.sessionId || backendSessionId;
    if (contextSessionId && activeTabId && contextSessionId !== activeTabId) {
      window.TARS_TAB_CACHE_DIAGNOSTICS.invalidate(tabCache, contextSessionId, 'context update', vsc.postMessage.bind(vsc));
      return;
    }
    if (statusWidgets.renderContextWidget) statusWidgets.renderContextWidget(m.contextInspector || { records: [] });
    return;
  }

  if (m.type === 'skillUpdate') {
    var skillSessionId = m.sessionId || backendSessionId;
    if (skillSessionId && activeTabId && skillSessionId !== activeTabId) {
      window.TARS_TAB_CACHE_DIAGNOSTICS.invalidate(tabCache, skillSessionId, 'skill update', vsc.postMessage.bind(vsc));
      return;
    }
    if (statusWidgets.renderSkillsWidget) statusWidgets.renderSkillsWidget(m.skills || { active: [], available: [] });
    return;
  }

  if (m.type === 'modelUpdate') {
    var modelSessionId = m.sessionId || backendSessionId;
    if (modelSessionId && activeTabId && modelSessionId !== activeTabId) {
      window.TARS_TAB_CACHE_DIAGNOSTICS.invalidate(tabCache, modelSessionId, 'model update', vsc.postMessage.bind(vsc));
      return;
    }
    if (statusWidgets.renderActiveModelWidget) statusWidgets.renderActiveModelWidget(m.activeModel || null);
    return;
  }

  if (m.type === 'usageUpdate') {
    var usageSessionId = m.sessionId || backendSessionId;
    if (usageSessionId && activeTabId && usageSessionId !== activeTabId) {
      window.TARS_TAB_CACHE_DIAGNOSTICS.invalidate(tabCache, usageSessionId, 'usage update', vsc.postMessage.bind(vsc));
      return;
    }
    if (statusWidgets.renderUsageWidget) statusWidgets.renderUsageWidget(m.usage || null);
    return;
  }

  var eventSessionId = m.sessionId || backendSessionId;
  if (m.type === 'sessionDrain') {
    handleSessionDrain(m);
    return;
  }
  if (m.type === 'queuedChatDeferred') {
    handleQueuedChatDeferred(m);
    return;
  }
  if (m.type === 'chatCancelled') handleChatCancelled(m);
  var isBackgroundEvent = eventSessionId && activeTabId && eventSessionId !== activeTabId;
  if (isBackgroundEvent && (m.type === 'userMessage' || m.type === 'progress' || m.type === 'toolTurn' || m.type === 'toolNotice' || m.type === 'text_delta' || m.type === 'reasoning_delta' || m.type === 'chatResult' || m.type === 'chatPlan' || m.type === 'chatCancelled' || m.type === 'chatError' || m.type === 'thinking' || m.type === 'serverLoad')) {
    if (m.type === 'chatError' && queuedSendNowPending(eventSessionId)) {
      queuedSendNowTargets.delete(eventSessionId);
      releaseSendingQueue(eventSessionId, true);
    }
    window.TARS_TAB_CACHE_DIAGNOSTICS.invalidate(tabCache, eventSessionId, 'background ' + m.type + ' event', vsc.postMessage.bind(vsc));
    return;
  }

  if (m.type === 'userMessage') {
    if (!m.text) return;
    addMsg('user', m.text);
    thinking = addMsg('assistant thinking', 'Sending\u2026');
    progressBlock = null;
    setBusy(true);
    return;
  }

  if (m.type === 'progress') {
    if (!busy) setBusy(true);
    markLiveTurnActivity();
    applyProgressLines(m.lines);
  }
  if (m.type === 'toolNotice') {
    showToolAvailabilityNotice(m.notice, m.turnId, true);
    return;
  }
  if (m.type === 'toolTurn') {
    var userRows = log.querySelectorAll('.msg.user');
    var currentUser = userRows.length ? userRows[userRows.length - 1] : null;
    if (currentUser && !currentUser.dataset.turnId && Number.isSafeInteger(m.turnId)) {
      currentUser.dataset.turnId = String(m.turnId);
    }
    return;
  }

  if (m.type === 'text_delta') {
    if (!busy) setBusy(true);
    markLiveTurnActivity();
    applyTextDelta(m.delta, false);
  }

  if (m.type === 'reasoning_delta') {
    if (!busy) setBusy(true);
    markLiveTurnActivity();
    applyReasoningDelta(m.delta, false);
  }

  if (m.type === 'chatResult') {
    if (m.sessionDraining === true) deferQueueUntilDrained(m.sessionId || queueSessionId());
    if (m.rejectedQueuedMessageId) acknowledgeQueuedMessage(m.sessionId || queueSessionId(), m.rejectedQueuedMessageId);
    else releaseSendingQueue(m.sessionId || queueSessionId(), true);
    clearLiveTurnUi();
    if (m.mode && VALID_MODES.indexOf(m.mode) >= 0) setMode(m.mode);
    var hasQuestions = !!(m.questions && m.questions.length);
    var awaitingApproval = m.approval === 'tool' || m.approval === 'plan';
    var bubbleText = hasQuestions ? (m.questionsPreamble || '') : m.text;
    (m.toolAvailability || []).forEach(function(notice) {
      showToolAvailabilityNotice(notice, m.turn_id);
    });
    var msgEl = addMsg('assistant', bubbleText, m.turn_id, m.turn_uid, m.nextAction, m.selectedWork, m.approval);
    showDeliveryProgress(msgEl, m.deliveryAssessment);
    if (hasQuestions) renderQuestionCard(msgEl, m.questions);
    if (awaitingApproval || hasQuestions) {
      if (window.tarsPlayTurnSound) window.tarsPlayTurnSound('waiting');
    } else {
      if (window.tarsPlayTurnResult) window.tarsPlayTurnResult(m.text, 'completed');
    }
    setBusy(false);
    userAtBottom = true;
    scrollToBottom();
    if (!resumeDrainedQueue(queueSessionId()) && !queuedSendNowPending(queueSessionId()) && currentQueue().length) flushQueue();
  }

  if (m.type === 'chatPlan') {
    releaseSendingQueue(m.sessionId || queueSessionId(), true);
    clearLiveTurnUi();
    if (m.mode && VALID_MODES.indexOf(m.mode) >= 0) setMode(m.mode);
    addMsg('assistant', m.text, m.turn_id, m.turn_uid);
    if (window.tarsPlayTurnSound) window.tarsPlayTurnSound('waiting');
    setBusy(false);
    userAtBottom = true;
    scrollToBottom();
    if (!resumeDrainedQueue(queueSessionId()) && !queuedSendNowPending(queueSessionId()) && currentQueue().length) flushQueue();
  }


  if (m.type === 'chatError') {
    queuedSendNowTargets.delete(eventSessionId);
    clearLiveTurnUi();
    addMsg('error', 'Error: ' + m.text);
    if (window.tarsPlayTurnSound) window.tarsPlayTurnSound('error'); setBusy(false);
    releaseSendingQueue(m.sessionId || queueSessionId(), true);
  }

  if (m.type === 'focusInput') {
    inp.focus();
  }

  if (m.type === 'pasteContext') {
    if (pasteResolve) {
      pasteResolve(m.context);
      pasteResolve = null;
    }
  }

  if (m.type === 'settingsData') {
    renderSettings(m.settings);
  }

  if (m.type === 'settingsSaved') {
    var updated = Array.isArray(m.updated) ? m.updated : [];
    var toast = document.getElementById('settingsToast');
    if (toast) {
      toast.textContent = m.error || 'Saved ' + (updated.length ? updated.join(', ') : '(no changes)');
      toast.classList.add('show');
      setTimeout(function() { toast.classList.remove('show'); }, 2500);
    }
    var saveBtn = document.getElementById('settingsSave');
    if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = 'Save'; }
    if (!m.error) {
      var qwenInput = settingsPanel.querySelector('[data-key="TARS_CLIENT_QWEN_API_KEY"]');
      if (qwenInput) {
        qwenInput.value = '';
        qwenInput.placeholder = m.qwenKeyConfigured ? 'Key saved (leave blank to keep)' : 'Your QwenCloud API key';
      }
      if (typeof m.qwenBase === 'string') {
        var qwenBaseInput = settingsPanel.querySelector('[data-key="TARS_CLIENT_QWEN_API_BASE"]');
        if (qwenBaseInput) qwenBaseInput.value = m.qwenBase;
      }
      var apiKeyInput = settingsPanel.querySelector('[data-key="TARS_CLIENT_API_KEY"]');
      if (apiKeyInput) {
        apiKeyInput.value = '';
        apiKeyInput.placeholder = m.apiKeyConfigured ? 'Key saved (leave blank to keep)' : 'Your TARS API key';
      }
      settingsPanel.querySelectorAll('[data-key="TARS_CLIENT_QWEN_CLEAR_KEY"], [data-key="TARS_CLIENT_CLEAR_API_KEY"]')
        .forEach(function(check) { check.checked = false; });
    }
  }

  if (m.type === 'userRulesData') {
    var ta = document.getElementById('userRulesText');
    if (ta) { ta.value = m.text || ''; ta.dataset.loaded = '1'; }
    var btn = document.getElementById('userRulesSave');
    if (btn) { btn.disabled = false; btn.textContent = 'Save user rules'; }
  }
  if (m.type === 'userRulesSaved') {
    flashRulesToast('userRulesToast', m.ok ? 'Saved' : 'Save failed');
    var btn = document.getElementById('userRulesSave');
    if (btn) { btn.disabled = false; btn.textContent = 'Save user rules'; }
  }
});
