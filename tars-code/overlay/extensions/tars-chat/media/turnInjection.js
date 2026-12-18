(function() {
  var input = document.getElementById('input');
  var backendScope = (vsc.getState() || {}).turnInjectionBackendScope || '';

  function restore(scope, byScope) {
    byScope = byScope || (vsc.getState() || {}).turnInjectionSubmissionsByBackend || {};
    return new Map((byScope[scope] || []).map(function(saved) {
      return [saved.sessionId, Object.assign({}, saved, {
        signature: null, sending: false, uncertain: true,
      })];
    }));
  }

  var submissions = restore(backendScope);

  function persist(byScope) {
    if (!backendScope) return;
    var state = vsc.getState() || {};
    byScope = byScope || Object.assign({}, state.turnInjectionSubmissionsByBackend || {});
    byScope[backendScope] = Array.from(submissions.values()).map(function(item) {
      return {
        sessionId: item.sessionId, messageId: item.messageId,
        draftText: item.draftText, display: item.display, files: item.files,
        accepted: !!item.accepted,
      };
    });
    vsc.setState(Object.assign({}, state, {
      turnInjectionBackendScope: backendScope,
      turnInjectionSubmissionsByBackend: byScope,
    }));
  }

  function signature() {
    return JSON.stringify([activeTabId, input.value, pendingFiles, pendingReferences]);
  }

  function clearDraft(submission) {
    if (activeTabId !== submission.sessionId) return;
    if (submission.signature === null && input.value === submission.draftText) {
      input.value = '';
      input.dispatchEvent(new Event('input'));
      return;
    }
    if (signature() !== submission.signature) return;
    input.value = '';
    input.style.height = '';
    pendingFiles = [];
    pendingReferences = [];
    renderThumbs();
    renderReferences();
    input.dispatchEvent(new Event('input'));
  }

  function acknowledge(submission, focus) {
    submission.accepted = true;
    submission.sending = false;
    submission.uncertain = false;
    if (activeTabId !== submission.sessionId) {
      persist();
      return;
    }
    var turnUid = 'steering:' + submission.messageId;
    var nodes = log.querySelectorAll('.msg.user[data-turn-uid]');
    var present = Array.from(nodes).some(function(node) { return node.dataset.turnUid === turnUid; });
    if (!present) {
      addMsg('user', submission.display + (submission.files ? ' [' + submission.files + ' image' + (submission.files > 1 ? 's' : '') + ']' : ''), null, turnUid);
    }
    if (window.TARS_COMMENTARY && window.TARS_COMMENTARY.reanchor) {
      window.TARS_COMMENTARY.reanchor();
    }
    if (submission.errorEl) submission.errorEl.remove();
    clearDraft(submission);
    submissions.delete(submission.sessionId);
    persist();
    updateSendButton();
    if (focus) input.focus();
  }

  window.TARS_TURN_INJECTION = {
    pending: function() {
      var submission = submissions.get(activeTabId);
      return !!(submission && submission.sending);
    },
    queueBlocked: function() {
      var submission = submissions.get(activeTabId);
      return !!(submission && (submission.signature === signature()
          || (submission.signature === null && input.value === submission.draftText))
        && (submission.sending || submission.uncertain || submission.accepted));
    },
    submit: function(text, files, references) {
      if (!activeTabId) return false;
      var submission = submissions.get(activeTabId);
      if (submission && submission.sending) return true;
      if (submission && submission.accepted) {
        var alreadySent = submission.signature === signature()
          || (submission.signature === null && input.value === submission.draftText);
        acknowledge(submission);
        if (alreadySent) return true;
        submission = undefined;
      }
      var fullText = formatReferencesForMessage() + text;
      if (!fullText && !files.length) return false;
      if (!submission || (submission.signature !== null && submission.signature !== signature())) {
        submission = {
          messageId: crypto.randomUUID(),
          sessionId: activeTabId,
        };
        submissions.set(activeTabId, submission);
      }
      submission.signature = signature();
      submission.draftText = input.value;
      submission.display = text || (references.length ? 'Shared context' : '');
      submission.files = files.length;
      submission.sending = true;
      submission.uncertain = false;
      persist();
      window.TARS_WEBVIEW_API.postMessage({
        type: 'injectIntoTurn', text: fullText, files: files,
        messageId: submission.messageId, sessionId: submission.sessionId,
      });
      updateSendButton();
      return true;
    },
  };

  window.addEventListener('message', function(event) {
    var message = event.data || {};
    if (message.type === 'backendContext') {
      var nextScope = message.backendScope;
      if (!nextScope || (nextScope === backendScope && !message.legacyBackendScope)) return;
      if (backendScope && backendScope !== nextScope) persist();
      var byScope = Object.assign({}, (vsc.getState() || {}).turnInjectionSubmissionsByBackend || {});
      var legacyScope = message.legacyBackendScope;
      if (legacyScope && legacyScope !== nextScope &&
          Object.prototype.hasOwnProperty.call(byScope, legacyScope)) {
        // An explicitly saved empty current list is authoritative too.
        if (!Object.prototype.hasOwnProperty.call(byScope, nextScope)) byScope[nextScope] = byScope[legacyScope];
        delete byScope[legacyScope];
      }
      backendScope = nextScope;
      submissions = restore(backendScope, byScope);
      persist(byScope);
      updateSendButton();
      return;
    }
    if (message.backendScope && message.backendScope !== backendScope) return;
    if (message.type === 'loadSession' && message.loading !== true) {
      var loaded = submissions.get(message.sessionId);
      if (loaded && (loaded.accepted || (message.history || []).some(function(entry) {
        return entry.steering_message_id === loaded.messageId;
      }))) acknowledge(loaded);
      else if (loaded && message.turnActive === false) {
        submissions.delete(message.sessionId);
        persist();
        updateSendButton();
      }
      return;
    }
    var submission = submissions.get(message.sessionId);
    if (!submission || message.messageId !== submission.messageId) return;
    if (message.type === 'turnInjectionAccepted') {
      acknowledge(submission, true);
    } else if (message.type === 'turnInjectionError') {
      submission.sending = false;
      submission.uncertain = message.definitive !== true;
      if (!submission.uncertain) submissions.delete(submission.sessionId);
      persist();
      if (submission.sessionId === activeTabId) {
        if (submission.errorEl) submission.errorEl.remove();
        submission.errorEl = addMsg('error', message.text);
        if (submission.uncertain) window.TARS_WEBVIEW_API.postMessage({ type: 'reloadSession' });
        input.focus();
      }
      updateSendButton();
    }
  });
  tabbar.addEventListener('click', function() {
    var submission = submissions.get(activeTabId);
    if (submission && submission.accepted) acknowledge(submission);
  });
})();
