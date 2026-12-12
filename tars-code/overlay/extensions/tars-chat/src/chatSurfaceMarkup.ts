import type { TarsChatSurface } from "./chatSurfaceBody";
import { requestInspectorIcon } from "./requestInspectorIcons";

export function buildChatSurfaceBody(surface: TarsChatSurface): string {
	if (surface === "dashboard") {
		return `<body class="sidebar-dashboard">
  <div id="backendBar">
    <span>Sessions</span>
  </div>
  <div id="repositoryList" aria-label="Repositories"></div>
  <div id="objectiveTreeWidget" hidden aria-label="Objective tree"></div>
  <div id="sessionDetails" class="collapsed">
    <button type="button" id="sessionDetailsToggle" aria-expanded="false" title="Show or hide session details">
      <span class="session-details-chevron" aria-hidden="true">&#9654;</span>
      <span class="session-details-title">Session</span>
      <code id="sessionDetailsPreview"></code>
    </button>
    <div id="sessionDetailsBody">
      <div id="sessionIdBar">
        <span class="session-id-label">Session ID</span>
        <code id="sessionIdText"></code>
        <button type="button" id="sessionIdCopyBtn" disabled title="Copy session ID" aria-label="Copy session ID">&#128203;</button>
      </div>
      <div id="taskWidget" hidden aria-label="Task list"></div>
      <div id="contextWidget" hidden aria-label="Context inspector"></div>
      <div id="usageWidget" hidden aria-label="Model usage"></div>
    </div>
  </div>
</body>`;
	}

	return `<body class="chat-main">
  <div id="topbar">
    <button id="openEditorChatBtn">Open Chat</button>
    <button id="newChatBtn">+ New</button>
    <select id="sessionSelect"><option value="">Open session...</option></select>
    <button id="exportBtn" title="Export session">&#8615;</button>
    <button id="importBtn" title="Import session">&#8613;</button>
    <button id="logsBtn" title="Fetch session logs">Logs</button>
    <button id="renameBtn" title="Rename session">Rename</button>
    <button id="deleteBtn" title="Delete session">&#128465;</button>
  </div>
  <div id="sessionIdBar">
    <span class="session-id-label">Session ID</span>
    <code id="sessionIdText"></code>
    <button type="button" id="sessionIdCopyBtn" disabled title="Copy session ID" aria-label="Copy session ID">&#128203;</button>
  </div>
  <div id="tabbar"></div>
  <div id="taskWidget" hidden aria-label="Task list"></div>
  <div id="contextWidget" hidden aria-label="Context inspector"></div>
  <div id="usageWidget" hidden aria-label="Model usage"></div>
  <div id="repositoryBar" aria-label="Repository actions">
    <span id="repositoryBarLabel"></span>
    <div id="repositoryBarActions">
      <div id="repositoryPullRequests" aria-label="Active pull requests"></div>
      <button type="button" id="repositoryOpenFileBtn" title="Open file from this repository">Open file</button>
      <button type="button" id="repositoryTerminalBtn" title="Toggle repository terminal">Terminal</button>
    </div>
  </div>
  <div id="banner">
    <span>\u26a0 TARS backend is not running</span>
    <button id="btnStart">Start backend</button>
    <button id="btnRetry">Retry</button>
  </div>
  <div id="log" tabindex="0" role="log" aria-label="Chat messages"></div>
  <div id="settingsPanel"></div>
  <div id="bar">
    <div id="thumbs"></div>
    <div id="barrow">
      <button id="settingsBtn" title="Settings">\u2699</button>
      <button type="button" id="llmRequestsBtn" title="Inspect exact LLM requests" aria-label="Inspect exact LLM requests">${requestInspectorIcon("inspect")}</button>
      <button id="attach" title="Attach image, PDF, or CSV" aria-label="Attach file">\ud83d\udcce</button>
      <input type="file" id="fileInput" accept="image/*,.pdf,application/pdf,.csv,text/csv" multiple style="display:none">
      <input type="hidden" id="modePicker" value="auto">
      <textarea id="input" placeholder="Ask TARS to inspect, edit, run, or explain\u2026" rows="1"></textarea>
      <button id="send">Send</button>
      <button id="queueForLater" style="display:none;padding:7px 14px;background:var(--vscode-button-secondaryBackground,#3c3c3c);color:var(--vscode-button-secondaryForeground,#ccc);border:none;border-radius:4px;cursor:pointer;white-space:nowrap" title="Send this message after the current turn">Queue</button>
    </div>
  </div>
</body>`;
}
