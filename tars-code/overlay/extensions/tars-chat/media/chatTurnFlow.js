function queueSessionId() {
  return activeTabId || backendSessionId || window.TARS_QUEUED_MESSAGES.PENDING_SESSION_ID;
}

function currentQueue() {
  var sessionId = queueSessionId();
  var current = window.TARS_QUEUED_MESSAGES.forSession(queuedMessage, sessionId);
  return sessionId === window.TARS_QUEUED_MESSAGES.PENDING_SESSION_ID ? current :
    current.concat(window.TARS_QUEUED_MESSAGES.forSession(queuedMessage, window.TARS_QUEUED_MESSAGES.PENDING_SESSION_ID));
}

function bindPendingQueue(sessionId, originId) {
  if (!sessionId || !originId) return;
  var originatingRequest = pendingQueueOriginId === originId;
  var changed = window.TARS_QUEUED_MESSAGES.bindPending(queuedMessage, sessionId, originId);
  if (!originatingRequest && !changed) return;
  if (originatingRequest) {
    pendingQueueOriginId = '';
    if (!activeTabId) backendSessionId = sessionId;
  }
  if (changed) saveQueuedMessages();
  renderQueue();
}

function assignPendingQueue(sessionId, messageId) {
  if (!window.TARS_QUEUED_MESSAGES.assignPending(queuedMessage, sessionId, messageId)) return;
  saveQueuedMessages();
  renderQueue();
}

function reconcileQueuedMessages(sessionId, acceptedIds, acceptedOrigins, turnActive) {
  if (!sessionId || !Array.isArray(acceptedIds)) return;
  (acceptedOrigins || []).forEach(function(originId) { bindPendingQueue(sessionId, originId); });
  if (window.TARS_QUEUED_MESSAGES.reconcile(queuedMessage, sessionId, acceptedIds, turnActive)) {
    saveQueuedMessages();
    renderQueue();
  }
}

function acknowledgeQueuedMessage(sessionId, messageId) {
  if (!window.TARS_QUEUED_MESSAGES.acknowledge(queuedMessage, sessionId, messageId)) return;
  saveQueuedMessages();
  renderQueue();
}

function releaseSendingQueue(sessionId, retryBlocked) {
  if (!window.TARS_QUEUED_MESSAGES.release(queuedMessage, sessionId, retryBlocked)) return false;
  saveQueuedMessages();
  renderQueue();
  return true;
}

function sendMessage(text, files, silent, approval, questionAnswers, queuedMessageId, savedMode, selectedNextActionSource) {
  if (!text && !approval && files.length === 0 && pendingReferences.length === 0) return;
  var pendingSession = queueSessionId() === window.TARS_QUEUED_MESSAGES.PENDING_SESSION_ID;
  if (pendingSession && !pendingQueueOriginId) {
    pendingQueueOriginId = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
  }
  var mode = savedMode || currentMode();
  var selectionSource = pendingReferences.length ? '' : selectedNextActionSource || '';
  if (!queuedMessageId) {
    var direct = window.TARS_QUEUED_MESSAGES.enqueue(queuedMessage, queueSessionId(), text, files, approval ? [] : pendingReferences.slice(), pendingQueueOriginId);
    direct.sending = true;
    direct.mode = mode;
    direct.approval = approval || null;
    direct.questionAnswers = questionAnswers || [];
    direct.selectedNextActionSource = selectionSource;
    queuedMessageId = direct.id;
    saveQueuedMessages();
    renderQueue();
  }
  var refPrefix = approval ? '' : formatReferencesForMessage();
  var fullText = refPrefix + text;
  if (!silent) {
    var display = text;
    if (pendingReferences.length > 0) {
      var refLabels = pendingReferences.map(function(r) {
        if (r.source === 'editor') {
          var l = (r.filePath || 'file') + ':' + r.startLine;
          if (r.endLine && r.endLine !== r.startLine) l += '-' + r.endLine;
          return l;
        }
        return 'Terminal' + (r.terminalName ? ' "' + r.terminalName + '"' : '');
      });
      display = refLabels.map(function(l) { return '[' + l + ']'; }).join(' ') + (text ? '\n' + text : '');
    }
    if (files.length) display += ' ' + files.map(function(f) { return '[' + f.name + ']'; }).join(' ');
    addMsg('user', display).dataset.queuedMessageId = queuedMessageId;
  }
  if (!approval) pendingReferences = [];
  renderReferences();
  thinking = addMsg('assistant thinking', 'Sending\u2026');
  progressBlock = null;
  setBusy(true);
  vsc.postMessage({
    type: 'chat',
    text: fullText,
    files: files,
    mode: mode,
    approval: approval || null,
    questionAnswers: questionAnswers || [],
    queuedMessageId: queuedMessageId || '',
    queueOriginId: pendingSession ? pendingQueueOriginId : '',
    selectedNextActionSource: selectionSource,
  });
}

function queueMessage(text, files, references) {
  window.TARS_QUEUED_MESSAGES.enqueue(queuedMessage, queueSessionId(), text, files, references || [], pendingQueueOriginId);
  saveQueuedMessages();
  renderQueue();
}

function renderQueue() {
  var visibleQueue = currentQueue();
  var unbound = visibleQueue.length && visibleQueue[0].sessionId === window.TARS_QUEUED_MESSAGES.PENDING_SESSION_ID;
  var container = document.getElementById('queue-indicator');
  if (!container) {
    container = document.createElement('div');
    container.id = 'queue-indicator';
    bar.parentNode.insertBefore(container, bar);
  }
  if (!visibleQueue.length) {
    container.innerHTML = '';
    container.style.display = 'none';
    return;
  }
  container.style.display = '';
  container.innerHTML = '';

  var header = document.createElement('div');
  header.className = 'queue-header';
  header.textContent = visibleQueue.length + ' Queued' + (unbound ? ' (session unconfirmed)' : visibleQueue[0].backendUnverified ? ' (backend and delivery unverified)' : visibleQueue[0].retryBlocked ? ' (retry manually)' : visibleQueue[0].sending ? ' (delivery unconfirmed)' : '');
  container.appendChild(header);

  var item = document.createElement('div');
  item.className = 'queue-item';

  var circle = document.createElement('span');
  circle.className = 'queue-circle';

  var msgText = document.createElement('span');
  msgText.className = 'queue-text';
  var queuedLabel = visibleQueue[0].text;
  var queuedApproval = visibleQueue[0].approval;
  if (!queuedLabel && queuedApproval) queuedLabel = (queuedApproval.decision === 'approve' ? 'Approve ' : 'Reject ') + queuedApproval.kind;
  if (!queuedLabel && visibleQueue[0].references && visibleQueue[0].references.length > 0) {
    queuedLabel = visibleQueue[0].references.map(function(ref) {
      if (ref.source === 'terminal') return 'Terminal paste';
      return ref.filePath || 'File paste';
    }).join(', ');
  }
  msgText.textContent = queuedLabel.length > 80 ? queuedLabel.slice(0, 80) + '\u2026' : queuedLabel;

  var actions = document.createElement('span');
  actions.className = 'queue-actions';

  var editBtn = document.createElement('button');
  editBtn.className = 'queue-action-btn';
  editBtn.innerHTML = '\u270f';
  editBtn.title = 'Edit';
  editBtn.addEventListener('click', function() {
    var index = window.TARS_QUEUED_MESSAGES.firstIndex(queuedMessage, visibleQueue[0].sessionId);
    if (index === -1) return;
    if (queuedMessage[index].sending) return;
    var q = queuedMessage.splice(index, 1)[0];
    saveQueuedMessages();
    inp.value = q.text || '';
    inp.dispatchEvent(new Event('input'));
    inp.style.height = '';
    inp.style.height = Math.min(inp.scrollHeight, MESSAGE_INPUT_MAX_HEIGHT) + 'px';
    pendingFiles = (q.files || []).slice(); pendingReferences = (q.references || []).slice();
    renderThumbs(); renderReferences(); renderQueue();
    updateSendButton();
    inp.focus();
  });

  var sendNowBtn = document.createElement('button');
  sendNowBtn.className = 'queue-action-btn';
  sendNowBtn.innerHTML = '\u2191';
  sendNowBtn.title = unbound ? 'Choose a session before sending' : visibleQueue[0].backendUnverified ? 'Edit and verify this message before sending' : busy ? 'Interrupt & send now' : visibleQueue[0].retryBlocked ? 'Retry queued message' : 'Send next queued message';
  sendNowBtn.disabled = !!(unbound || visibleQueue[0].backendUnverified);
  sendNowBtn.addEventListener('click', function() {
    requestQueuedSendNow(visibleQueue[0]);
  });

  var deleteBtn = document.createElement('button');
  deleteBtn.className = 'queue-action-btn';
  deleteBtn.innerHTML = '\ud83d\uddd1';
  deleteBtn.title = 'Delete';
  deleteBtn.addEventListener('click', function() {
    var index = window.TARS_QUEUED_MESSAGES.firstIndex(queuedMessage, visibleQueue[0].sessionId);
    if (index === -1) return;
    if (queuedMessage[index].sending) return;
    queuedMessage.splice(index, 1);
    saveQueuedMessages();
    renderQueue();
    updateSendButton();
  });

  actions.appendChild(editBtn);
  actions.appendChild(sendNowBtn);
  if (unbound && activeTabId) {
    var moveBtn = document.createElement('button');
    moveBtn.className = 'queue-action-btn';
    moveBtn.textContent = 'Move to this session';
    moveBtn.addEventListener('click', function() { assignPendingQueue(activeTabId, visibleQueue[0].id); });
    actions.appendChild(moveBtn);
  }
  actions.appendChild(deleteBtn);

  item.appendChild(circle);
  item.appendChild(msgText);
  item.appendChild(actions);
  container.appendChild(item);
}

function flushQueue() {
  var sessionId = queueSessionId();
  if (sessionId === window.TARS_QUEUED_MESSAGES.PENDING_SESSION_ID || drainingSessions.has(sessionId)) return;
  var q = window.TARS_QUEUED_MESSAGES.beginDispatch(queuedMessage, sessionId);
  if (q) {
    saveQueuedMessages();
    renderQueue();
    pendingReferences = (q.references || []).slice();
    sendMessage(q.text, q.files, false, q.approval || null, q.questionAnswers || [], q.id, q.mode, q.selectedNextActionSource);
  }
}

window.addEventListener('tarsSkillImprovementReviewRequested', function() {
  if (busy) {
    queueMessage(SKILL_IMPROVEMENT_REVIEW_PROMPT, [], []);
    return;
  }
  sendMessage(SKILL_IMPROVEMENT_REVIEW_PROMPT, []);
});

var busyWatchdog = null;
var lastProgressTime = 0;
var STREAM_IDLE_MS = 31 * 60 * 1000;
var liveTurnWatchdogApi = window.TARS_LIVE_TURN_WATCHDOG && window.TARS_LIVE_TURN_WATCHDOG.createLiveTurnWatchdog;
var liveTurnWatchdog = typeof liveTurnWatchdogApi === 'function'
  ? liveTurnWatchdogApi({
      onProbe: function(state) {
        if (thinking) {
          thinking.textContent = 'Reconnecting…';
        } else {
          thinking = addMsg('assistant thinking', 'Reconnecting…');
        }
        vsc.postMessage({ type: 'reloadSession', reason: 'live_turn_watchdog', state: state });
      },
    })
  : null;

function markLiveTurnActivity() {
  lastProgressTime = Date.now();
  if (liveTurnWatchdog) {
    liveTurnWatchdog.markActivity();
  }
}

function setBusy(val) {
  busy = val;
  if (!val) cancelRequested = false;
  updateSendButton();
  if (!val && serverLoadHintEl && serverLoadHintEl.parentNode) {
    serverLoadHintEl.remove();
    serverLoadHintEl = null;
  }
  if (liveTurnWatchdog) {
    if (val) {
      markLiveTurnActivity();
    }
    liveTurnWatchdog.setBusy(val);
    if (!val && busyWatchdog) {
      clearInterval(busyWatchdog);
      busyWatchdog = null;
    }
    return;
  }
  if (val) {
    markLiveTurnActivity();
    if (!busyWatchdog) {
      busyWatchdog = setInterval(function() {
        if (!busy) { clearInterval(busyWatchdog); busyWatchdog = null; return; }
        if (Date.now() - lastProgressTime > STREAM_IDLE_MS) {
          clearInterval(busyWatchdog);
          busyWatchdog = null;
          if (thinking) {
            thinking.textContent = 'Reconnecting…';
          } else {
            thinking = addMsg('assistant thinking', 'Reconnecting…');
          }
          vsc.postMessage({ type: 'reloadSession' });
        }
      }, 30000);
    }
  } else {
    if (busyWatchdog) { clearInterval(busyWatchdog); busyWatchdog = null; }
  }
}

function updateSendButton() {
  var hasDraft = !!(inp.value.trim() || pendingFiles.length || pendingReferences.length);
  snd.textContent = busy && !hasDraft ? 'Stop' : 'Send';
  snd.className = busy && !hasDraft ? 'stop' : '';
  snd.disabled = busy && (cancelRequested || !!(window.TARS_TURN_INJECTION && window.TARS_TURN_INJECTION.pending()));
  var queue = document.getElementById('queueForLater');
  if (queue) { queue.style.display = busy && hasDraft ? '' : 'none'; queue.disabled = !!(window.TARS_TURN_INJECTION && window.TARS_TURN_INJECTION.queueBlocked()); }
}

function requestCancel() {
  if (cancelRequested) return;
  cancelRequested = true;
  updateSendButton();
  vsc.postMessage({ type: 'cancelChat' });
}

function progressCategory(text) {
  if (!text) return null;
  if (text.indexOf('Thinking') === 0) return 'thinking';
  if (text.indexOf('\u26A1') === 0) return 'tokens';
  if (text.indexOf('Updating tasks') === 0 || text.indexOf('Editing task') === 0) return 'tasks';
  if (text.indexOf('Code review') === 0 || text.indexOf('Review found') === 0 || text.indexOf('Reviewer') === 0) return 'review';
  if (text.indexOf('Reasoning') === 0) return 'reasoning';
  return null;
}

/** Non-transient tool rows (Editing, Reading, …) only flip to done when the next non-transient line arrives; transient lines must explicitly clear them when first shown. */
function finalizeRunningToolProgressRows(container) {
  if (!container) return;
  var prevRunning = container.querySelectorAll('.action-row.running:not(.transient)');
  for (var pi = 0; pi < prevRunning.length; pi++) {
    prevRunning[pi].classList.remove('running');
    prevRunning[pi].classList.add('done');
    var prevIcon = prevRunning[pi].querySelector('.action-icon');
    if (prevIcon) prevIcon.textContent = '\u2713';
  }
}

function applyProgressLines(lines) {
  if (thinking) { thinking.remove(); thinking = null; }
  if (!progressBlock) {
    progressBlock = document.createElement('div');
    progressBlock.className = 'progress-block';
    log.appendChild(progressBlock);
  }
  if (serverLoadHintEl && serverLoadHintEl.parentNode !== progressBlock) {
    progressBlock.insertBefore(serverLoadHintEl, progressBlock.firstChild);
  }
  for (var li = 0; li < lines.length; li++) {
    var lineText = lines[li];
    var category = progressCategory(lineText);
    if (category) {
      var existing = progressBlock.querySelector('.action-row.transient[data-progress-category="' + category + '"]');
      if (existing) {
        var existingLabel = existing.querySelector('.action-text');
        if (existingLabel) existingLabel.textContent = lineText;
        var existingIcon = existing.querySelector('.action-icon');
        if (existingIcon) existingIcon.textContent = progressIcon(lineText);
        progressBlock.appendChild(existing);
        continue;
      }
      finalizeRunningToolProgressRows(progressBlock);
    } else {
      // Mark previous non-transient running rows as done.
      finalizeRunningToolProgressRows(progressBlock);
      // Also mark done any transient rows whose category is a one-shot signal
      // (tasks, review, reasoning) — they should not stay yellow after the next
      // real tool call starts. Only 'thinking' and 'tokens' stay live.
      var liveCategories = { thinking: true, tokens: true };
      var prevTransientDone = progressBlock.querySelectorAll('.action-row.running.transient');
      for (var ti = 0; ti < prevTransientDone.length; ti++) {
        var cat = prevTransientDone[ti].getAttribute('data-progress-category');
        if (!liveCategories[cat]) {
          prevTransientDone[ti].classList.remove('running');
          prevTransientDone[ti].classList.add('done');
          var tIcon = prevTransientDone[ti].querySelector('.action-icon');
          if (tIcon) tIcon.textContent = '\u2713';
        }
      }
    }
    var row = document.createElement('div');
    row.className = 'action-row running' + (category ? ' transient' : '');
    if (category) row.setAttribute('data-progress-category', category);
    var icon = document.createElement('span');
    icon.className = 'action-icon';
    icon.textContent = progressIcon(lineText);
    var label = document.createElement('span');
    label.className = 'action-text';
    label.textContent = lineText;
    row.appendChild(icon);
    row.appendChild(label);
    row.addEventListener('click', (function(r) {
      return function() { r.classList.toggle('expanded'); };
    })(row));
    progressBlock.appendChild(row);
  }
  scrollToBottom();
}

function applyTextDelta(delta, replace) {
  if (thinking) { thinking.remove(); thinking = null; }
  finalizeRunningToolProgressRows(progressBlock);
  streamingText = replace ? delta : (streamingText + delta);
  if (!streamingBubble) {
    streamingBubble = document.createElement('div');
    streamingBubble.className = 'msg assistant streaming';
    log.appendChild(streamingBubble);
  }
  streamingBubble.innerHTML = renderMarkdown(streamingText);
  addCopyButtons(streamingBubble);
  scrollToBottom();
}

function applyReasoningDelta(delta, replace) {
  if (thinking) { thinking.remove(); thinking = null; }
  finalizeRunningToolProgressRows(progressBlock);
  reasoningStreamText = replace ? delta : (reasoningStreamText + delta);
  if (!reasoningStreamEl) {
    reasoningStreamEl = document.createElement('details');
    reasoningStreamEl.className = 'reasoning-stream';
    reasoningStreamEl.open = true;
    var rsSum = document.createElement('summary');
    rsSum.textContent = 'Thinking';
    reasoningStreamEl.appendChild(rsSum);
    var rsPre = document.createElement('pre');
    rsPre.className = 'reasoning-stream-body';
    reasoningStreamEl.appendChild(rsPre);
    log.appendChild(reasoningStreamEl);
  }
  var bodyEl = reasoningStreamEl.querySelector('.reasoning-stream-body');
  if (bodyEl) bodyEl.textContent = reasoningStreamText;
  scrollToBottom();
}

function restoreLiveStream(liveStream) {
  if (!liveStream) return;
  if (streamingBubble) { streamingBubble.remove(); streamingBubble = null; }
  if (reasoningStreamEl) { reasoningStreamEl.remove(); reasoningStreamEl = null; }
  if (progressBlock) { progressBlock.remove(); progressBlock = null; }
  streamingText = '';
  reasoningStreamText = '';
  setBusy(true);
  if (liveStream.progress_lines && liveStream.progress_lines.length) {
    applyProgressLines(liveStream.progress_lines);
  }
  if (liveStream.reasoning_text) {
    applyReasoningDelta(liveStream.reasoning_text, true);
  }
  if (liveStream.commentary_messages) {
    window.TARS_COMMENTARY.restore(liveStream.commentary_messages);
  }
  if (liveStream.streaming_text) {
    applyTextDelta(liveStream.streaming_text, true);
  }
}

function renderThumbs() {
  thumbs.innerHTML = '';
  pendingFiles.forEach(function(f, i) {
    const wrap = document.createElement('div');
    wrap.className = 'thumb';
    wrap.title = f.name;
    if ((f.mime || '').startsWith('image/')) {
      const img = document.createElement('img');
      img.src = 'data:' + f.mime + ';base64,' + f.data;
      wrap.appendChild(img);
    } else {
      const tile = document.createElement('div');
      tile.className = 'thumb-file';
      tile.textContent = f.name;
      wrap.appendChild(tile);
    }
    const del = document.createElement('button');
    del.className = 'del';
    del.setAttribute('aria-label', 'Remove ' + f.name);
    del.textContent = '\u00d7';
    del.addEventListener('click', function() { pendingFiles.splice(i, 1); renderThumbs(); });
    wrap.appendChild(del);
    thumbs.appendChild(wrap);
  });
}

function renderReferences() {
  var container = document.getElementById('refs');
  if (!container) {
    container = document.createElement('div');
    container.id = 'refs';
    thumbs.parentNode.insertBefore(container, thumbs);
  }
  container.innerHTML = '';
  pendingReferences.forEach(function(ref, i) {
    var chip = document.createElement('div');
    chip.className = 'ref-chip';
    var icon = ref.source === 'terminal' ? '\u25b6' : '\u{1F4C4}';
    var label = '';
    if (ref.source === 'editor') {
      label = (ref.filePath || 'file') + ':' + ref.startLine;
      if (ref.endLine && ref.endLine !== ref.startLine) label += '-' + ref.endLine;
    } else {
      label = 'Terminal' + (ref.terminalName ? ' "' + ref.terminalName + '"' : '');
    }
    var iconEl = document.createElement('span');
    iconEl.className = 'ref-icon';
    iconEl.textContent = icon;
    var labelEl = document.createElement('span');
    labelEl.className = 'ref-label';
    labelEl.textContent = label;
    chip.appendChild(iconEl);
    chip.appendChild(labelEl);
    var del = document.createElement('button');
    del.className = 'ref-del';
    del.textContent = '\u00d7';
    del.addEventListener('click', function() { pendingReferences.splice(i, 1); renderReferences(); });
    chip.appendChild(del);
    container.appendChild(chip);
  });
  updateSendButton();
}

function formatReferencesForMessage() {
  if (pendingReferences.length === 0) return '';
  var parts = [];
  pendingReferences.forEach(function(ref) {
    if (ref.source === 'editor') {
      var loc = (ref.filePath || 'file') + ':' + ref.startLine;
      if (ref.endLine && ref.endLine !== ref.startLine) loc += '-' + ref.endLine;
      parts.push('[ref: ' + loc + ']\n```' + (ref.languageId || '') + '\n' + ref.text + '\n```');
    } else {
      var tname = ref.terminalName ? ' "' + ref.terminalName + '"' : '';
      parts.push('[ref: Terminal' + tname + ']\n```\n' + ref.text + '\n```');
    }
  });
  return parts.join('\n\n') + '\n\n';
}

function normalizeAttachmentMime(file) {
  var lower = (file.name || '').toLowerCase();
  if (lower.endsWith('.csv')) return 'text/csv';
  if (lower.endsWith('.pdf')) return 'application/pdf';
  return (file.type || '').trim().toLowerCase() || 'application/octet-stream';
}

function isSupportedAttachment(file) {
  if (!file) return false;
  var mime = normalizeAttachmentMime(file);
  return mime.startsWith('image/') || mime === 'application/pdf' || mime === 'text/csv';
}

function readFileAsBase64(file) {
  return new Promise(function(resolve, reject) {
    const reader = new FileReader();
    reader.onerror = function() { reject(reader.error); };
    reader.onload = function() {
      const b64 = reader.result.split(',')[1];
      var mime = normalizeAttachmentMime(file);
      var fallbackName = mime === 'application/pdf' ? 'document.pdf'
        : mime === 'text/csv' ? 'data.csv' : 'image.png';
      resolve({ name: file.name || fallbackName, mime: mime, data: b64 });
    };
    reader.readAsDataURL(file);
  });
}

async function addFiles(fileList) {
  for (const f of fileList) {
    if (!f) continue;
    if (!isSupportedAttachment(f)) {
      addMsg('error', 'Unsupported attachment: ' + f.name);
    } else if (normalizeAttachmentMime(f) === 'text/csv' && f.size > 10 * 1024 * 1024) {
      addMsg('error', f.name + ' exceeds the 10 MB CSV limit.');
    } else {
      try {
        pendingFiles.push(await readFileAsBase64(f));
      } catch {
        addMsg('error', 'Could not read attachment: ' + f.name);
      }
    }
  }
  renderThumbs();
}
