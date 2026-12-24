export type TarsChatSurface = "chat" | "dashboard";

export interface TarsChatSurfaceScriptUris {
	nonce: string;
	chatModesUri: string;
	tabCacheDiagnosticsUri: string;
	liveTurnWatchdogUri: string;
	markedUri: string;
	sessionLoadRefreshUri: string;
	sessionPickerUri: string;
	tabSessionCacheUri: string;
	queuedMessagesUri: string;
	nextActionControlsUri: string;
	questionCardUri: string;
	composerDraftUri: string;
	repositoryBarUri: string;
	repositoryDeletionUiUri: string;
	scriptUri: string;
	chatModuleUris: string[];
	turnIdsUri: string;
	turnInjectionUri: string;
	usageWidgetUri: string;
	statusWidgetsUri: string;
	objectiveTreeWidgetUri: string;
	tarsSoundsUri: string;
	workspaceHubUri: string;
}

export function buildChatSurfaceScripts(surface: TarsChatSurface, uris: TarsChatSurfaceScriptUris): string {
	if (surface === "dashboard") {
		return `<script nonce="${uris.nonce}" src="${uris.usageWidgetUri}"></script><script nonce="${uris.nonce}" src="${uris.statusWidgetsUri}"></script><script nonce="${uris.nonce}" src="${uris.objectiveTreeWidgetUri}"></script><script nonce="${uris.nonce}">
(function() {
  const vscodeApi = acquireVsCodeApi();
  window.TARS_WEBVIEW_API = vscodeApi;
  const sessionIdText = document.getElementById('sessionIdText');
  const sessionIdCopyBtn = document.getElementById('sessionIdCopyBtn');
  const sessionIdBar = document.getElementById('sessionIdBar');
  let currentSessionId = '';

  function setSessionId(sessionId) {
    currentSessionId = sessionId || '';
    if (sessionIdText) sessionIdText.textContent = currentSessionId;
    if (sessionIdCopyBtn) {
      sessionIdCopyBtn.disabled = !currentSessionId;
      sessionIdCopyBtn.title = currentSessionId ? 'Copy session ID' : 'No session id';
    }
  }

  if (sessionIdCopyBtn) {
    sessionIdCopyBtn.addEventListener('click', function() {
      if (currentSessionId) vscodeApi.postMessage({ type: 'copySessionId', sessionId: currentSessionId });
    });
  }

  window.addEventListener('tarsSkillImprovementReviewRequested', function(event) {
    var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
    vscodeApi.postMessage({
      type: 'requestSkillImprovementReview',
      sessionId: currentSessionId || '',
      turnId: detail.turnId == null ? null : detail.turnId,
    });
  });

  window.addEventListener('message', function(event) {
    const message = event.data || {};
    const widgets = window.TARS_STATUS_WIDGETS || {};
    if (message.type === 'sessionIdCopied') {
      if (sessionIdBar) {
        sessionIdBar.classList.add('copy-flash');
        setTimeout(function() { sessionIdBar.classList.remove('copy-flash'); }, 600);
      }
      return;
    }
    if (message.type === 'loadSession') {
      const loadedId = message.sessionId || '';
      if (message.background !== true) setSessionId(loadedId);
      if (widgets.setUsageSession) widgets.setUsageSession(loadedId);
      const context = message.contextInspector || (message.liveStream && message.liveStream.context_inspector) || { records: [] };
      const skills = message.skills || (message.liveStream && message.liveStream.skills) || { active: [], available: [] };
      const usage = message.usage || (message.liveStream && message.liveStream.usage) || null;
      if (widgets.renderSessionSideWidgets) {
        widgets.renderSessionSideWidgets(
          message.taskList || [],
          context,
          skills,
          message.background === true || message.loading === true,
          usage,
        );
      }
      if (widgets.renderActiveModelWidget && message.background !== true && message.loading !== true) {
        widgets.renderActiveModelWidget(message.activeModel || (message.liveStream && message.liveStream.active_model) || null);
      }
      return;
    }
    const shouldAcceptSessionScopedUpdate = function(messageSessionId) {
      if (!messageSessionId) return false;
      return String(messageSessionId) === currentSessionId;
    };
    if (message.type === 'taskUpdate' && widgets.renderTaskWidget) {
      if (!shouldAcceptSessionScopedUpdate(message.sessionId)) return;
      widgets.renderTaskWidget(message.tasks || []);
      return;
    }
    if (message.type === 'contextUpdate' && widgets.renderContextWidget) {
      if (!shouldAcceptSessionScopedUpdate(message.sessionId)) return;
      widgets.renderContextWidget(message.contextInspector || { records: [] });
      return;
    }
    if (message.type === 'skillUpdate' && widgets.renderSkillsWidget) {
      if (!shouldAcceptSessionScopedUpdate(message.sessionId)) return;
      widgets.renderSkillsWidget(message.skills || { active: [], available: [] });
      return;
    }
    if (message.type === 'modelUpdate' && widgets.renderActiveModelWidget) {
      if (!shouldAcceptSessionScopedUpdate(message.sessionId)) return;
      widgets.renderActiveModelWidget(message.activeModel || null);
      return;
    }
    if (message.type === 'usageUpdate' && widgets.renderUsageWidget) {
      if (!shouldAcceptSessionScopedUpdate(message.sessionId)) return;
      widgets.renderUsageWidget(message.usage || null);
    }
  });
})();
</script><script nonce="${uris.nonce}" src="${uris.workspaceHubUri}"></script><script nonce="${uris.nonce}">
(function() {
  const api = window.TARS_WEBVIEW_API;
  if (!api) return;
  const state = api.getState() || {};
  if (state.tarsDashboardSurfaceInitialized) {
    api.postMessage({ type: 'webviewReady' });
    return;
  }
  api.setState(Object.assign({}, state, { tarsDashboardSurfaceInitialized: true }));
})();
</script>`;
	}

	return `<script nonce="${uris.nonce}" src="${uris.markedUri}"></script>
  <script nonce="${uris.nonce}" src="${uris.chatModesUri}"></script><script nonce="${uris.nonce}" src="${uris.tarsSoundsUri}"></script><script nonce="${uris.nonce}" src="${uris.statusWidgetsUri}"></script><script nonce="${uris.nonce}" src="${uris.liveTurnWatchdogUri}"></script>
  <script nonce="${uris.nonce}" src="${uris.questionCardUri}"></script><script nonce="${uris.nonce}" src="${uris.turnIdsUri}"></script><script nonce="${uris.nonce}" src="${uris.sessionLoadRefreshUri}"></script><script nonce="${uris.nonce}" src="${uris.tabCacheDiagnosticsUri}"></script><script nonce="${uris.nonce}" src="${uris.tabSessionCacheUri}"></script><script nonce="${uris.nonce}" src="${uris.sessionPickerUri}"></script><script nonce="${uris.nonce}" src="${uris.queuedMessagesUri}"></script><script nonce="${uris.nonce}" src="${uris.scriptUri}"></script>${uris.chatModuleUris.map(uri => `<script nonce="${uris.nonce}" src="${uri}"></script>`).join('')}<script nonce="${uris.nonce}" src="${uris.composerDraftUri}"></script><script nonce="${uris.nonce}" src="${uris.repositoryDeletionUiUri}"></script><script nonce="${uris.nonce}">
  (function() {
    const api = window.TARS_WEBVIEW_API;
    if (!api) return;
    const state = api.getState() || {};
    if (state.tarsChatSurfaceInitialized) {
      api.postMessage({ type: 'webviewReady' });
      return;
    }
    api.setState(Object.assign({}, state, { tarsChatSurfaceInitialized: true }));
  })();
  </script><script nonce="${uris.nonce}" src="${uris.nextActionControlsUri}"></script><script nonce="${uris.nonce}" src="${uris.turnInjectionUri}"></script><script nonce="${uris.nonce}" src="${uris.repositoryBarUri}"></script>
  <script nonce="${uris.nonce}">
  (function() {
    // The server previews the frozen batch as { working_directory, operations: [{ tool, arguments }] }.
    function showOperations(message, control) {
      var code = message.querySelector('pre code');
      var preview;
      try { preview = JSON.parse(code.textContent); } catch (error) { return; }
      if (!preview || !Array.isArray(preview.operations) || !preview.operations.length) return;
      var list = document.createElement('div'); list.className = 'approval-operations';
      function add(name, value) {
        var row = document.createElement('div'); row.className = 'approval-argument';
        var key = document.createElement('span'); key.textContent = name;
        var text = document.createElement('code'); text.textContent = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
        row.appendChild(key); row.appendChild(text); list.appendChild(row);
      }
      preview.operations.forEach(function(operation) {
        var tool = document.createElement('div'); tool.className = 'approval-tool'; tool.textContent = operation.tool;
        list.appendChild(tool);
        Object.keys(operation.arguments || {}).forEach(function(name) {
          if (name !== 'approval_required') add(name, operation.arguments[name]);
        });
      });
      add('in', preview.working_directory);
      Array.prototype.forEach.call(message.childNodes, function(node) {
        if (node.nodeType === 1 && node !== control && (node.tagName === 'P' || node.contains(code))) node.style.display = 'none';
      });
      control.insertBefore(list, control.children[1]);
    }
    function addApprovalControls(message) {
      var turnUid = message.dataset.turnUid;
      var kind = message.dataset.approval;
      if ((kind !== 'tool' && kind !== 'plan') || !turnUid ||
          message.dataset.approvalReady === 'true' || typeof window.sendMessage !== 'function') return;
      message.dataset.approvalReady = 'true';
      var control = document.createElement('div'); control.className = 'tool-approval-control';
      var label = document.createElement('div'); label.className = 'tool-approval-label'; label.textContent = kind === 'plan' ? 'Execute this plan?' : 'Approve this tool action?';
      var approve = document.createElement('button'); approve.className = 'tool-approval-btn'; approve.type = 'button'; approve.textContent = kind === 'plan' ? 'Execute plan' : 'Approve';
      var cancel = document.createElement('button'); cancel.className = 'tool-approval-btn secondary'; cancel.type = 'button'; cancel.textContent = kind === 'plan' ? 'Reject' : 'Cancel';
      function submit(decision) {
        approve.disabled = true; cancel.disabled = true;
        window.sendMessage('', [], true, { kind: kind, decision: decision, target: turnUid });
      }
      approve.addEventListener('click', function() { submit('approve'); });
      cancel.addEventListener('click', function() { submit('reject'); });
      control.appendChild(label); control.appendChild(approve); control.appendChild(cancel); message.appendChild(control);
      if (kind === 'tool') showOperations(message, control);
    }
    function renderMessageControls() {
      var messages = document.querySelectorAll('.msg.assistant[data-turn-uid]:not(.thinking):not(.streaming)');
      for (var i = 0; i < messages.length; i++) {
        var isLatest = i === messages.length - 1;
        if (isLatest) addApprovalControls(messages[i]);
        var control = messages[i].querySelector('.tool-approval-control');
        if (control) control.style.display = isLatest ? '' : 'none';
      }
    }
    new MutationObserver(renderMessageControls).observe(document.body, { attributes: true, attributeFilter: ['class'], childList: true, subtree: true });
    renderMessageControls();
  })();
  </script>`;
}
