function rebuildSessionDropdown(sessions, currentId) {
  sessionSelect.innerHTML = '';
  var placeholder = document.createElement('option');
  placeholder.value = '';
  placeholder.textContent = 'Open session\u2026';
  placeholder.disabled = true;
  placeholder.selected = true;
  sessionSelect.appendChild(placeholder);
  for (var rsi = 0; rsi < sessions.length; rsi++) {
    var opt = document.createElement('option');
    opt.value = sessions[rsi].id;
    opt.textContent = sessions[rsi].title || 'Untitled';
    if (sessions[rsi].id === currentId) opt.textContent += ' (current)';
    sessionSelect.appendChild(opt);
  }
}

newChatBtn.addEventListener('click', function() {
  saveCurrentTab();
  pendingComposerFocusForNewSession = true;
  tarsApi.postMessage({ type: 'newSession' });
});
sessionSelect.addEventListener('change', function() {
  window.TARS_SESSION_PICKER.select(sessionSelect, function(selectedId) {
    pendingComposerFocusSessionId = selectedId;
    switchTab(selectedId, true);
  });
});
exportBtn.addEventListener('click', function() {
  if (activeTabId) {
    tarsApi.postMessage({ type: 'exportSession', sessionId: activeTabId });
  }
});
if (logsBtn) {
  logsBtn.addEventListener('click', function() {
    if (activeTabId) {
      tarsApi.postMessage({ type: 'fetchSessionDebugLogs', sessionId: activeTabId, tailLines: 800 });
    }
  });
}
importBtn.addEventListener('click', function() {
  tarsApi.postMessage({ type: 'importSession' });
});
if (sessionIdCopyBtn) {
  sessionIdCopyBtn.addEventListener('click', function(e) {
    e.stopPropagation();
    var toCopy = activeTabId || offlineSessionIdHint;
    if (!toCopy) return;
    tarsApi.postMessage({ type: 'copySessionId', sessionId: toCopy });
  });
}
deleteBtn.addEventListener('click', function() {
  if (!activeTabId) return;
  var tabTitle = 'Untitled';
  for (var di = 0; di < openTabs.length; di++) {
    if (openTabs[di].id === activeTabId) { tabTitle = openTabs[di].title; break; }
  }
  tarsApi.postMessage({ type: 'deleteSession', sessionId: activeTabId, title: tabTitle });
});
if (renameBtn) {
  renameBtn.addEventListener('click', function() {
    promptRenameSession(activeTabId);
  });
}
var llmRequestsBtn = document.getElementById('llmRequestsBtn');
if (llmRequestsBtn) {
  llmRequestsBtn.addEventListener('click', function() {
    if (activeTabId) tarsApi.postMessage({ type: 'inspectLlmRequests', sessionId: activeTabId });
  });
}

function addMsg(cls, text, turnId, turnUid, nextAction, selectedWork, approval) {
  var emptyState = log.querySelector('.empty-state');
  if (emptyState) emptyState.remove();
  const d = document.createElement('div');
  d.className = 'msg ' + cls;
  if (turnId != null) d.dataset.turnId = String(turnId);
  if (turnUid) d.dataset.turnUid = turnUid;
  if (approval === 'tool' || approval === 'plan') d.dataset.approval = approval;
  d.tarsMessageText = text;
  d.tarsNextAction = nextAction || null;
  d.tarsSelectedWork = selectedWork || null;
  var turnIds = window.TARS_TURN_IDS;
  var badge = turnIds && turnIds.createBadge ? turnIds.createBadge(turnUid) : null;
  if (cls.indexOf('assistant') !== -1 && cls.indexOf('thinking') === -1) {
    d.innerHTML = renderMarkdown(text);
    addCopyButtons(d);
  } else {
    d.textContent = text;
  }
  if (badge) d.insertBefore(badge, d.firstChild);
  if (turnUid && llmRequestsBtn) {
    var requestButton = document.createElement('button');
    requestButton.type = 'button';
    requestButton.className = 'llm-request-button';
    requestButton.title = 'Inspect exact LLM requests for this turn';
    requestButton.setAttribute('aria-label', requestButton.title);
    requestButton.innerHTML = llmRequestsBtn.innerHTML;
    requestButton.addEventListener('click', function(event) {
      event.stopPropagation();
      if (activeTabId) tarsApi.postMessage({
        type: 'inspectLlmRequests', sessionId: activeTabId, turnUid: turnUid,
      });
    });
    d.insertBefore(requestButton, badge ? badge.nextSibling : d.firstChild);
  }
  if (cls.indexOf('thinking') === -1 && cls.indexOf('cancelled') === -1 && cls.indexOf('error') === -1 && cls.indexOf('stale-turn-hint') === -1) {
    var trigger = document.createElement('button');
    trigger.className = 'msg-menu-trigger';
    trigger.textContent = '\u22EF';
    trigger.addEventListener('click', function(e) {
      e.stopPropagation();
      showMsgMenu(e, d, text, cls);
    });
    d.appendChild(trigger);
  }
  log.appendChild(d);
  scrollToBottom();
  return d;
}

function renderQuestionCard(containerEl, questions, answers) {
  return window.TARS_QUESTION_CARD.renderQuestionCard({
    container: containerEl,
    questions: questions,
    answers: answers,
    onSubmit: function(submission) {
      sendMessage(submission.text, [], false, null, submission.answers);
    },
    onRendered: scrollToBottom,
  });
}

/** Index of the newest assistant entry still waiting on an answer, or -1. */
function pendingQuestionIndex(history) {
  for (var i = history.length - 1; i >= 0; i--) {
    var entry = history[i];
    if (!entry || entry.role !== 'assistant') continue;
    var extras = entry.extras || {};
    var questions = extras.questions;
    if (!questions || !questions.length) continue;
    var answers = extras.question_answers;
    if (answers && answers.length) continue;
    return i;
  }
  return -1;
}

function addInterruptedTurnHint(lastTurn) {
	var box = document.createElement('div');
	box.className = 'stale-turn-hint';
	var copy = document.createElement('div');
	if (lastTurn && lastTurn.assistant_text) {
		copy.textContent = (
			'The previous turn was interrupted before TARS finished replying. '
			+ 'Type your next message and TARS will pick up from the saved session state.'
		);
	} else {
		copy.textContent = (
			'The previous turn ended without a final reply '
			+ '(reload, restart, or disconnect). Send a new message to continue.'
		);
	}
	box.appendChild(copy);

	var actions = document.createElement('div');
	actions.className = 'stale-turn-actions';
	var btn = document.createElement('button');
	btn.className = 'stale-turn-btn';
	btn.textContent = 'Prefill "Please continue"';
	btn.addEventListener('click', function() {
		box.remove();
		if (typeof input !== 'undefined' && input) {
			input.value = 'Please continue';
			input.focus();
		}
	});
	actions.appendChild(btn);
	box.appendChild(actions);
	log.appendChild(box);
	scrollToBottom();
	return box;
}

var activeMenu = null;

function showMsgMenu(e, msgEl, rawText, cls, selectedText) {
  closeMsgMenu();
  var menu = document.createElement('div');
  menu.className = 'ctx-menu';

  if (selectedText) {
    var copySelItem = document.createElement('div');
    copySelItem.className = 'ctx-menu-item';
    copySelItem.textContent = 'Copy Selection';
    copySelItem.addEventListener('click', function() {
      navigator.clipboard.writeText(selectedText);
      closeMsgMenu();
    });
    menu.appendChild(copySelItem);
  }

  // A card with only a question has no message text.
  if (rawText) {
    var copyItem = document.createElement('div');
    copyItem.className = 'ctx-menu-item';
    copyItem.textContent = 'Copy Message';
    copyItem.addEventListener('click', function() {
      navigator.clipboard.writeText(rawText);
      closeMsgMenu();
    });
    menu.appendChild(copyItem);
  }

  if (cls.indexOf('assistant') !== -1) {
    var sep = document.createElement('div');
    sep.className = 'ctx-menu-sep';
    menu.appendChild(sep);

    var newChatItem = document.createElement('div');
    newChatItem.className = 'ctx-menu-item';
    newChatItem.textContent = 'Start New Chat';
    newChatItem.addEventListener('click', function() {
      closeMsgMenu();
      tarsApi.postMessage({ type: 'newSession' });
    });
    menu.appendChild(newChatItem);
  }

  if (!menu.childElementCount) return;
  document.body.appendChild(menu);
  var rect = e.target.getBoundingClientRect();
  var pointer = e.type === 'contextmenu';
  menu.style.top = Math.max(4, Math.min(pointer ? e.clientY : rect.bottom + 2, window.innerHeight - menu.offsetHeight - 4)) + 'px';
  menu.style.left = Math.max(4, Math.min(pointer ? e.clientX : rect.left, window.innerWidth - menu.offsetWidth - 4)) + 'px';
  activeMenu = menu;
}

function closeMsgMenu() {
  if (activeMenu) {
    activeMenu.remove();
    activeMenu = null;
  }
}

document.addEventListener('click', closeMsgMenu);
// A click elsewhere in the window.
window.addEventListener('blur', closeMsgMenu);
document.addEventListener('keydown', function(e) { if (e.key === 'Escape') closeMsgMenu(); });
document.addEventListener('contextmenu', function(e) {
  var msgEl = e.target.closest('.msg');
  if (msgEl) {
    var sel = window.getSelection();
    var savedSel = sel ? sel.toString().trim() : '';
    e.preventDefault();
    var rawText = msgEl.tarsMessageText ?? msgEl.textContent;
    var cls = msgEl.className || '';
    showMsgMenu(e, msgEl, rawText, cls, savedSel);
  }
});

function addCompletedCommand(text) {
  var parsed = parsePlanItems(text);
  var commands = parsed.items.length > 0 ? parsed.items : [text];
  for (var ci = 0; ci < commands.length; ci++) {
    var row = document.createElement('div');
    row.className = 'completed-cmd';
    var icon = document.createElement('span');
    icon.className = 'cmd-icon';
    icon.textContent = '\u2713';
    var codeEl = document.createElement('code');
    codeEl.textContent = commands[ci];
    row.appendChild(icon);
    row.appendChild(codeEl);
    log.appendChild(row);
  }
}

function parsePlanItems(text) {
  const lines = text.split('\n');
  const items = [];
  const preamble = [];
  var i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const stripped = line.trim();
    if (/^[-*\u2022]\s+/.test(stripped) || /^\d+[.)]\s+/.test(stripped)) {
      var cmd = stripped.replace(/^[-*\u2022]\s+/, '').replace(/^\d+[.)]\s+/, '');
      var heredocMatch = cmd.match(/<<'?(\w+)'?\s*$/);
      if (heredocMatch) {
        var terminator = heredocMatch[1];
        var bodyLines = [cmd];
        i++;
        while (i < lines.length) {
          var bodyLine = lines[i];
          bodyLines.push(bodyLine);
          if (bodyLine.trim() === terminator) { i++; break; }
          i++;
        }
        items.push(bodyLines.join('\n'));
      } else {
        items.push(cmd);
        i++;
      }
    } else {
      if (stripped && items.length === 0) preamble.push(stripped);
      i++;
    }
  }
  return { preamble: preamble.join('\n'), items };
}
