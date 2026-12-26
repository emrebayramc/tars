import type { PageResources } from "./host";

export type TarsChatSurface = "chat" | "dashboard";

/** Page scripts in the `media` directory, in the order they depend on each other. */
const SCRIPTS: Record<TarsChatSurface, string[]> = {
	dashboard: ["workspaceHub", "surfaceReady"],
	chat: [
		"marked.min", "chatModes", "tarsSounds", "statusWidgets", "liveTurnWatchdog", "questionCard", "turnIds", "sessionLoadRefresh",
		"tabCacheDiagnostics", "tabSessionCache", "sessionPicker", "queuedMessages", "chat",
		"chatResourceSyntax", "chatArtifacts", "chatSessionUi", "backendQueueScope", "attachments", "chatTurnFlow",
		"chatComposer", "chatDeliveryProgress", "chatCommentary", "chatMessages", "chatBackendScope",
		"composerDraft", "repositoryDeletionUi", "surfaceReady", "nextActionControls", "turnInjection", "repositoryBar", "approvals",
	],
};

const CHAT_SURFACE_STYLES = `
    *{box-sizing:border-box;margin:0;padding:0}
    body{font-family:var(--sans);font-size:13px;height:100vh;display:flex;flex-direction:column;background:var(--bg);color:var(--text)}
    #banner{display:none;align-items:center;gap:10px;padding:10px 14px;background:var(--panel);border-bottom:1px solid var(--border);font-size:12px}
    #banner button{padding:4px 10px;background:var(--primary);color:var(--on-primary);border:none;border-radius:3px;cursor:pointer;font-size:12px}
    #log{flex:1;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:10px;user-select:text;-webkit-user-select:text;cursor:text;outline:none}
    #log:focus{outline:1px solid var(--accent)}
    #llmRequestsBtn,.llm-request-button{display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;flex:0 0 28px;padding:0;border:0;border-radius:4px;background:transparent;color:var(--muted);cursor:pointer;vertical-align:middle}
    #llmRequestsBtn:hover,.llm-request-button:hover{background:var(--hover);color:var(--text)}
    #llmRequestsBtn:focus-visible,.llm-request-button:focus-visible{outline:1px solid var(--accent)}
    .user .llm-request-button{color:inherit}
    .msg{padding:9px 13px;border-radius:8px;max-width:92%;line-height:1.45;word-break:break-word}
    .user{background:var(--primary);color:var(--on-primary);align-self:flex-end}
    .assistant{background:var(--raised);border:1px solid var(--border-strong);align-self:flex-start}
    .chat-image{display:block;max-width:960px;min-height:32px;margin:8px 0;overflow-wrap:anywhere}
    .chat-image img,.chat-remote-image{display:block;max-width:100%;height:auto}
    .chat-image a{display:inline-block;max-width:100%}
    .chat-image a:has(img){cursor:zoom-in}
    .chat-image-status{color:var(--muted)}
    .chat-image-error{color:var(--bad);margin-right:6px}
    .chat-image-retry{width:28px;height:28px;margin-right:6px;border:1px solid var(--border-strong);border-radius:4px;background:var(--hover);color:var(--text);cursor:pointer;vertical-align:middle}
    .chat-image-retry:hover{background:var(--selected)}
    .tool-approval-control{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:10px;padding-top:8px;border-top:1px solid var(--border)}
    .tool-approval-label{flex-basis:100%;font-size:11px;color:var(--muted)}
    .approval-operations{flex-basis:100%;display:flex;flex-direction:column;gap:4px;margin-bottom:6px;max-height:45vh;overflow-y:auto}
    .approval-tool{font-weight:600}.approval-tool:not(:first-child){margin-top:8px}
    .approval-argument{display:flex;gap:8px;align-items:baseline}
    .approval-argument span{flex:0 0 auto;min-width:72px;color:var(--muted)}
    .approval-argument code{flex:1;min-width:0;white-space:pre-wrap;overflow-wrap:anywhere}
    .tool-approval-btn{padding:5px 10px;background:var(--primary);color:var(--on-primary);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600}
    .tool-approval-btn:hover{background:var(--primary-hover)}
    .tool-approval-btn.secondary{background:var(--hover);color:var(--text)}
    .tool-approval-btn.secondary:hover{background:var(--selected)}
    .next-action-control{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px;padding-top:8px;border-top:1px solid var(--border)}
    .next-action-button{flex:0 0 auto;max-width:100%;padding:5px 10px;background:var(--primary);color:var(--on-primary);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600;white-space:nowrap;text-align:center}
    .next-action-button:hover:not(:disabled){background:var(--primary-hover)}
    .next-action-button:disabled{opacity:.55;cursor:default}
    .progress-block{background:transparent;align-self:flex-start;padding:4px 6px;max-width:92%;display:flex;flex-direction:column;gap:2px}
    .server-load-hint{font-size:11px;line-height:1.35;color:var(--muted);opacity:.92;padding:2px 6px 4px;border-bottom:1px dashed var(--border);margin-bottom:2px;max-width:100%;word-break:break-word}
    .turn-evidence{align-self:stretch;max-width:96%;margin:6px 0;font-size:11.5px;border:1px solid var(--border);border-radius:6px;padding:6px 8px;background:transparent}
    .turn-evidence summary{cursor:pointer;font-weight:600;color:var(--muted)}
    .turn-evidence-round{margin-top:8px}
    .turn-evidence-label{opacity:.85;margin-bottom:2px}
    .turn-evidence-pre{white-space:pre-wrap;word-break:break-word;margin:0;max-height:240px;overflow:auto;font-family:var(--mono);font-size:11px}
    .thinking{opacity:.8;font-style:italic;animation:pulse 1.5s ease-in-out infinite}
    .reasoning-stream{align-self:flex-start;max-width:96%;margin:4px 0;font-size:11.5px;border:1px solid var(--border);border-radius:6px;padding:4px 8px;background:transparent}
    .reasoning-stream summary{cursor:pointer;font-weight:600;color:var(--muted);font-size:11px}
    .reasoning-stream-body{white-space:pre-wrap;word-break:break-word;margin:6px 0 0;font-family:var(--mono);font-size:11px;line-height:1.35;max-height:220px;overflow:auto;color:var(--muted)}
    .streaming::after{content:'\\25AE';animation:blink 0.8s step-end infinite;margin-left:2px;opacity:.7}
    @keyframes blink{50%{opacity:0}}
    .error{background:var(--bad-bg);border:1px solid transparent;align-self:flex-start;white-space:pre-wrap;font-family:var(--mono);font-size:12px;max-width:100%;overflow-x:auto;word-break:break-word}
    .cancelled{opacity:.5;font-style:italic;align-self:flex-start;font-size:11.5px;padding:2px 6px}
    .stale-turn-hint{align-self:flex-start;max-width:92%;font-size:12px;line-height:1.45;color:var(--muted);padding:8px 12px;border:1px dashed var(--border);border-radius:8px;background:transparent}
    .stale-turn-actions{display:flex;gap:8px;margin-top:8px}
    .stale-turn-btn{padding:4px 10px;background:var(--primary);color:var(--on-primary);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600}
    .stale-turn-btn:hover{background:var(--primary-hover)}
    .history-divider{text-align:center;font-size:11px;color:var(--muted);opacity:.5;padding:4px 0 8px}
    #topbar{display:flex;align-items:center;gap:8px;padding:6px 10px;border-bottom:1px solid var(--border);flex-shrink:0}
    .chat-main #topbar,.chat-main #sessionIdBar,.chat-main #tabbar,.chat-main #taskWidget,.chat-main #contextWidget{display:none}
    #repositoryBar{display:none;align-items:center;justify-content:space-between;gap:10px;padding:6px 12px;border-bottom:1px solid var(--border);flex-shrink:0;background:transparent}
    #repositoryBar[data-visible="true"]{display:flex}
    #repositoryBarLabel{font-size:12px;font-weight:600;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #repositoryBarActions{display:flex;align-items:center;gap:6px;flex-shrink:0}
    #repositoryPullRequests{display:flex;align-items:center;gap:4px}
    .repository-pr{display:flex;align-items:center;gap:2px;font-family:var(--mono);font-size:11px;color:var(--muted)}
    .repository-pr-review{width:22px;height:22px;padding:0;border:none;border-radius:4px;background:transparent;color:var(--muted);cursor:pointer;font-size:13px;line-height:1}
    .repository-pr-review:hover{background:var(--hover);color:var(--text)}
    .pr-review-actions{align-self:flex-start;display:flex;flex-direction:column;gap:8px;max-width:92%;padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--raised)}
    .pr-review-actions-title{font-size:12px;font-weight:600}
    .pr-review-actions-buttons{display:flex;gap:6px;flex-wrap:wrap}
    .pr-review-action{padding:5px 10px;border:1px solid var(--border-strong);border-radius:4px;background:var(--hover);color:var(--text);cursor:pointer;font-size:12px}
    .pr-review-action:hover{background:var(--primary);color:var(--on-primary)}
    .pr-review-action:disabled{opacity:.55;cursor:default}
    #repositoryOpenFileBtn,#repositoryTerminalBtn{padding:3px 9px;background:var(--hover);color:var(--text);border:none;border-radius:4px;cursor:pointer;font-size:11px;font-weight:600;white-space:nowrap}
    #repositoryOpenFileBtn:hover,#repositoryTerminalBtn:hover{background:var(--primary);color:var(--on-primary)}
    #repositoryList{display:flex;flex-direction:column;gap:8px;padding:8px 10px;border-bottom:1px solid var(--border);flex:1;min-height:0;overflow-y:auto}
    .repository-group{flex:0 0 auto;border:1px solid var(--border);border-radius:6px;overflow:hidden;background:transparent}
    .repository-group.active{border-color:var(--accent)}
    .repository-header{display:flex;align-items:center;gap:2px;padding:3px 4px;background:transparent}
    .repository-toggle,.repository-select,.repository-new-session,.repository-session{border:none;background:transparent;color:var(--text);font-family:inherit;text-align:left;cursor:pointer}
    .repository-toggle{width:22px;height:24px;flex-shrink:0;border-radius:4px;text-align:center;font-size:11px;line-height:1;color:var(--muted)}
    .repository-select{flex:1;padding:4px 6px;font-size:12px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .repository-new-session{width:24px;height:24px;border-radius:4px;text-align:center;font-size:16px;line-height:1}
    .repository-new-session:disabled{opacity:.45;cursor:default}
    .repository-toggle:hover,.repository-new-session:hover,.repository-select:hover,.repository-session:hover{background:var(--hover)}
    .repository-visibility{width:100%;padding:6px 8px;border:0;background:transparent;color:var(--accent);font-family:inherit;text-align:left;cursor:pointer}
    .repository-visibility:hover{background:var(--hover)}
    .repository-group.hidden-repository{opacity:.65}
    .repository-remove{flex-shrink:0;width:22px;height:22px;padding:0;border:none;border-radius:4px;background:transparent;color:var(--muted);font-family:inherit;font-size:11px;line-height:1;cursor:pointer;opacity:0}
    .repository-dismiss{opacity:.75}
    .repository-header:hover .repository-remove,.repository-remove:focus-visible{opacity:1}
    .repository-remove:hover{background:var(--hover);color:var(--bad)}
    .repository-add{flex:0 0 auto;padding:6px 8px;border:1px dashed var(--border);border-radius:6px;background:transparent;color:var(--muted);font-family:inherit;font-size:12px;text-align:center;cursor:pointer}
    .repository-add:hover{background:var(--hover);color:var(--text)}
    .repository-sessions{display:flex;flex-direction:column;padding:2px}
    .repository-group.collapsed .repository-sessions, .repository-group.collapsed .repository-load-more{display:none}
    .repository-session-row{display:flex;align-items:center;gap:2px;border-radius:3px}
    .repository-session-row:hover{background:var(--hover)}
    .repository-session-row.active{background:var(--selected)}
    .repository-session{flex:1;min-width:0;padding:4px 8px;border-radius:3px;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--muted)}
    .repository-session-row.active .repository-session{color:var(--text)}
    .repository-session-action{flex-shrink:0;width:22px;height:22px;padding:0;border:none;border-radius:3px;background:transparent;color:var(--muted);font-family:inherit;font-size:11px;line-height:1;cursor:pointer;opacity:0}
    .repository-session-row:hover .repository-session-action,.repository-session-action:focus-visible{opacity:1}
    .repository-session-action:hover{background:var(--hover);color:var(--text)}
    .repository-session-action.danger:hover{color:var(--bad)}
    .repository-session-action.copied{opacity:1;color:var(--good)}
    .repository-empty{padding:8px 4px;color:var(--muted);font-size:12px}
    .activity-dot{flex-shrink:0;width:7px;height:7px;margin:0 4px;border-radius:50%;background:var(--running);animation:tars-activity-pulse 1.2s ease-in-out infinite}
    @keyframes tars-activity-pulse{0%,100%{opacity:.25;transform:scale(.75)}50%{opacity:1;transform:scale(1)}}
    .repository-group.busy{border-color:var(--running)}
    .repository-session-row.busy .repository-session{color:var(--text)}
    .repository-load-more{display:block;width:calc(100% - 12px);margin:2px 6px 6px;padding:4px;border:0;border-radius:3px;background:transparent;color:var(--accent);font-family:inherit;font-size:12px;cursor:pointer}
    .repository-load-more:hover{background:var(--hover)}
    .repository-load-more:disabled{opacity:.65;cursor:default}
    @media (prefers-reduced-motion:reduce){.activity-dot{animation:none;opacity:1}}
    #newChatBtn{padding:4px 10px;background:var(--primary);color:var(--on-primary);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600;white-space:nowrap}
    #newChatBtn:hover{background:var(--primary-hover)}
    #sessionSelect{flex:1;padding:4px 8px;background:var(--raised);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;font-family:inherit;font-size:12px;min-width:0}
    #sessionSelect:focus{outline:1px solid var(--accent);border-color:var(--accent)}
    #sessionIdBar{display:flex;align-items:center;gap:8px;padding:4px 10px;border-bottom:1px solid var(--border);flex-shrink:0;background:transparent}
    #sessionIdBar .session-id-label{color:var(--muted);text-transform:uppercase;letter-spacing:.04em;font-weight:600;font-size:10px;flex-shrink:0}
    #sessionIdText{font-family:var(--mono);font-size:11px;color:var(--text);user-select:all;word-break:break-all;cursor:text;flex:1;min-width:0}
    #sessionIdBar.copy-flash #sessionIdText,#sessionIdBar.copy-flash #sessionIdCopyBtn{color:var(--good);border-color:var(--good)}
    #sessionIdCopyBtn{flex-shrink:0;width:28px;height:28px;padding:0;border:1px solid var(--border-strong);border-radius:4px;background:var(--raised);color:var(--muted);cursor:pointer;font-size:15px;line-height:1;display:flex;align-items:center;justify-content:center}
    #sessionIdCopyBtn:hover:not(:disabled){color:var(--text);border-color:var(--accent);background:var(--hover)}
    #sessionIdCopyBtn:disabled{opacity:.35;cursor:default}
    #tabbar{display:flex;align-items:center;gap:2px;padding:2px 6px;border-bottom:1px solid var(--border);flex-shrink:0;overflow-x:auto;scrollbar-width:none}
    #tabbar::-webkit-scrollbar{display:none}
    #taskWidget{flex-shrink:0;border-bottom:1px solid var(--border);background:transparent;font-size:11px;color:var(--text)}
    #taskWidget[hidden]{display:none}
    #taskWidget .tw-header{display:flex;align-items:center;justify-content:space-between;padding:6px 10px;cursor:pointer;user-select:none;font-weight:600;letter-spacing:.02em}
    #taskWidget .tw-title{display:flex;align-items:center;gap:6px;text-transform:uppercase;font-size:10px;color:var(--muted)}
    #taskWidget .tw-counts{font-size:10px;color:var(--muted);font-weight:500}
    #taskWidget .tw-list{padding:2px 10px 8px;display:flex;flex-direction:column;gap:2px;max-height:180px;overflow-y:auto}
    #taskWidget.collapsed .tw-list{display:none}
    #taskWidget .tw-item{display:flex;align-items:flex-start;gap:6px;padding:2px 0;line-height:1.4}
    #taskWidget .tw-icon{flex-shrink:0;width:14px;text-align:center;font-family:var(--mono)}
    #taskWidget .tw-desc{flex:1;word-break:break-word}
    #taskWidget .tw-item.completed .tw-desc{color:var(--muted);text-decoration:line-through;opacity:.7}
    #taskWidget .tw-item.cancelled .tw-desc{color:var(--muted);text-decoration:line-through;opacity:.5}
    #taskWidget .tw-item.in_progress .tw-icon{color:var(--running)}
    #taskWidget .tw-item.completed .tw-icon{color:var(--good)}
    #taskWidget .tw-item.cancelled .tw-icon{color:var(--muted)}
    #taskWidget .tw-item.pending .tw-icon{color:var(--muted)}
    #taskWidget .tw-chev{display:inline-block;width:10px;text-align:center;font-size:10px;color:var(--muted)}
    #contextWidget{flex-shrink:0;border-bottom:1px solid var(--border);background:transparent;font-size:11px;color:var(--text)}
    #contextWidget[hidden]{display:none}
    #contextWidget .ctw-header{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:6px 10px;cursor:pointer;user-select:none;font-weight:600;letter-spacing:.02em}
    #contextWidget .ctw-title{display:flex;align-items:center;gap:6px;text-transform:uppercase;font-size:10px;color:var(--muted);flex-shrink:0}
    #contextWidget .ctw-counts{font-size:10px;color:var(--muted);font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #contextWidget .ctw-list{padding:2px 10px 8px;display:flex;flex-direction:column;gap:4px;max-height:220px;overflow-y:auto}
    #contextWidget.collapsed .ctw-list{display:none}
    #contextWidget .ctw-stats{font-size:10px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #contextWidget .ctw-row{display:grid;grid-template-columns:minmax(78px,1fr) 2fr minmax(34px,auto);align-items:center;gap:8px;line-height:1.3}
    #contextWidget .ctw-label{color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #contextWidget .ctw-bar{height:5px;border-radius:999px;background:var(--raised);overflow:hidden}
    #contextWidget .ctw-fill{display:block;height:100%;border-radius:999px;background:var(--running)}
    #contextWidget .ctw-value{font-family:var(--mono);font-size:10px;color:var(--muted);text-align:right}
    #contextWidget .ctw-chev{display:inline-block;width:10px;text-align:center;font-size:10px;color:var(--muted)}
    .tab{display:flex;align-items:center;gap:4px;padding:4px 8px;font-size:11px;border-radius:4px 4px 0 0;cursor:pointer;white-space:nowrap;color:var(--muted);border:1px solid transparent;border-bottom:none;max-width:160px}
    .tab:hover{background:var(--hover);color:var(--text)}
    .tab.active{background:var(--bg);color:var(--text);border-color:var(--border)}
    .tab-title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .tab.has-update .tab-title::after{content:'\\2022';color:var(--running);margin-left:4px;font-size:14px;line-height:1;vertical-align:middle}
    .tab-close{width:16px;height:16px;display:flex;align-items:center;justify-content:center;border-radius:3px;border:none;background:none;color:var(--muted);cursor:pointer;font-size:12px;line-height:1;padding:0;flex-shrink:0;opacity:0;transition:opacity .1s}
    .tab:hover .tab-close,.tab.active .tab-close{opacity:.6}
    .tab-close:hover{opacity:1!important;background:var(--hover)}
    #exportBtn,#importBtn,#renameBtn,#deleteBtn{padding:4px 8px;background:transparent;color:var(--muted);border:1px solid var(--border-strong);border-radius:4px;cursor:pointer;font-size:14px;line-height:1}
    #exportBtn:hover,#importBtn:hover,#renameBtn:hover{color:var(--text);border-color:var(--accent)}
    #deleteBtn:hover{color:var(--bad);border-color:transparent}
    .assistant p{margin:0 0 2px 0}.assistant p:last-child{margin-bottom:0}
    .assistant h1,.assistant h2,.assistant h3,.assistant h4{margin:6px 0 2px;font-weight:600}.assistant h1{font-size:16px}.assistant h2{font-size:14px}.assistant h3{font-size:13px}
    .assistant ul,.assistant ol{margin:0 0 2px 18px}.assistant li{margin:0}.assistant li p{margin:0}
    .assistant code{font-family:var(--mono);font-size:12px;background:var(--code);padding:1px 5px;border-radius:3px}
    .assistant code.inline-path-link{cursor:pointer;color:var(--accent)}
    .assistant code.inline-path-link:hover{text-decoration:underline;background:var(--hover)}
    .assistant pre{margin:8px 0;position:relative}.assistant pre code{display:block;padding:10px 12px;border-radius:6px;overflow-x:auto;white-space:pre;background:var(--code)}
    .code-actions{position:absolute;top:6px;right:6px;display:flex;gap:4px;opacity:0;transition:opacity .15s}
    .assistant pre:hover .code-actions{opacity:1}
    .copy-btn,.apply-btn{padding:3px 8px;font-size:11px;background:var(--hover);color:var(--text);border:none;border-radius:3px;cursor:pointer}
    .copy-btn:hover,.apply-btn:hover{background:var(--primary);color:var(--on-primary)}
    .apply-btn{background:var(--primary);color:var(--on-primary)}
    .apply-btn:disabled{opacity:.5;cursor:default}
    .code-ref-header{display:flex;align-items:center;gap:6px;padding:4px 10px;font-size:11px;background:var(--code);border:1px solid var(--border-strong);border-bottom:none;border-radius:4px 4px 0 0;color:var(--accent);font-family:var(--mono);user-select:none}
    .code-ref-header:hover{background:var(--hover);text-decoration:underline}
    .code-ref-icon{opacity:.8;font-size:10px}
    .code-ref-path{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .code-ref-lines{opacity:.7;font-size:10px}
    .code-ref-header + pre{margin-top:0;border-top-left-radius:0;border-top-right-radius:0}
    .assistant strong{font-weight:600}.assistant em{font-style:italic}
    .assistant a{color:var(--accent);text-decoration:none}.assistant a:hover{text-decoration:underline}
    .assistant blockquote{border-left:3px solid var(--border-strong);margin:6px 0;padding:4px 12px;opacity:.85}
    .assistant hr{border:none;border-top:1px solid var(--border-strong);margin:10px 0}
    .assistant table{border-collapse:collapse;margin:8px 0;font-size:12px}.assistant th,.assistant td{border:1px solid var(--border-strong);padding:4px 8px}.assistant th{background:var(--code);font-weight:600}
    .action-row{display:flex;align-items:center;gap:6px;padding:3px 8px;font-size:12px;color:var(--muted);align-self:flex-start;cursor:pointer;border-radius:4px;transition:background .1s}
    .action-row:hover{background:var(--hover)}
    .action-row .action-icon{font-size:13px;flex-shrink:0;width:16px;text-align:center}
    .action-row .action-text{font-family:var(--mono);font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .action-row.expanded .action-text{white-space:pre-wrap;overflow:visible;text-overflow:unset}
    .action-row.done .action-icon{color:var(--good)}
    .action-row.running .action-icon{color:var(--warn);animation:pulse 1.2s ease-in-out infinite}
    .action-row.running .action-text::after{content:'';animation:dots 1.4s steps(4,end) infinite}
    @keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}
    @keyframes dots{0%{content:''}25%{content:'.'}50%{content:'..'}75%{content:'...'}}
    .msg-menu-trigger{position:absolute;top:4px;right:4px;width:24px;height:20px;background:none;border:none;color:var(--muted);cursor:pointer;font-size:14px;line-height:20px;text-align:center;border-radius:3px;opacity:0;transition:opacity .1s}
    .msg:hover .msg-menu-trigger{opacity:.6}.msg-menu-trigger:hover{opacity:1!important;background:var(--hover)}
    .msg{position:relative}
    .turn-id-badge{display:inline-block;font-size:10px;font-family:var(--mono);opacity:.45;margin-right:6px;vertical-align:middle;cursor:default;user-select:all;-webkit-user-select:all}
    .user .turn-id-badge{float:right;margin-right:0;margin-left:6px}
    .ctx-menu{position:fixed;z-index:9999;background:var(--raised);border:1px solid var(--border);border-radius:5px;padding:4px 0;min-width:160px;box-shadow:0 4px 12px rgba(0,0,0,.3)}
    .ctx-menu-item{padding:6px 16px;font-size:12px;cursor:pointer;display:flex;align-items:center;gap:8px;color:var(--text)}
    .ctx-menu-item:hover{background:var(--hover);color:var(--text)}
    .ctx-menu-sep{height:1px;background:var(--border);margin:4px 0}
    .empty-state{display:flex;flex-direction:column;align-items:center;justify-content:center;flex:1;gap:10px;opacity:.4;padding:40px 20px;text-align:center}
    .empty-state .es-icon{font-size:36px;opacity:.5}
    .empty-state .es-title{font-size:14px;font-weight:600}
    .empty-state .es-hint{font-size:12px;color:var(--muted)}
    .question-card{margin-top:8px;display:flex;flex-direction:column;gap:12px;background:var(--raised);border:1px solid var(--accent);border-radius:8px;padding:12px 14px}
    .question-block{display:flex;flex-direction:column;gap:8px}
    .question-prompt{font-size:13px;font-weight:600;line-height:1.45;word-break:break-word}
    .question-options{display:flex;flex-direction:column;gap:6px}
    .question-option-btn{text-align:left;padding:8px 12px;background:var(--raised);color:var(--text);border:1px solid var(--border-strong);border-radius:6px;cursor:pointer;font-size:13px;line-height:1.4;transition:background .12s,border-color .12s}
    .question-option-scope{display:block;margin-top:2px;font-size:11px;color:var(--muted);opacity:.85}
    .question-option-btn.selected .question-option-scope{color:inherit}
    .question-option-btn:hover{background:var(--hover);border-color:var(--accent)}
    .question-option-btn.selected{background:var(--primary);color:var(--on-primary);border-color:var(--primary)}
    .question-option-btn:disabled{cursor:default;opacity:.55}
    .question-actions{display:flex;gap:8px;flex-wrap:wrap}
    .question-submit-btn{padding:6px 16px;background:var(--primary);color:var(--on-primary);border:none;border-radius:4px;cursor:pointer;font-size:13px;font-weight:600}
    .question-submit-btn:hover{background:var(--primary-hover)}
    .question-other-btn{padding:6px 14px;background:transparent;color:var(--muted);border:1px solid var(--border-strong);border-radius:4px;cursor:pointer;font-size:13px}
    .question-other-btn:hover{color:var(--text)}
    .question-other-btn{align-self:flex-start}
    .question-other-input{width:100%;box-sizing:border-box;padding:6px 8px;background:var(--raised);color:var(--text);border:1px solid var(--accent);border-radius:6px;font-family:inherit;font-size:13px;line-height:1.4;resize:vertical}
    .question-other-input:disabled{opacity:.7}
    .question-hint{font-size:12px;color:var(--bad)}
    .question-card.answered .question-option-btn:not(.selected){opacity:.4}
    .question-card.answered .question-other-btn{display:none}
    .question-card.answered .question-actions{display:none}
    #queue-indicator{padding:6px 10px;border-top:1px solid var(--border);font-size:12px}
    .queue-header{color:var(--muted);font-size:11px;font-weight:600;margin-bottom:4px}
    .queue-item{display:flex;align-items:center;gap:6px;padding:4px 6px;background:var(--raised);border:1px solid var(--border-strong);border-radius:4px}
    .queue-circle{width:8px;height:8px;border-radius:50%;border:1.5px solid var(--muted);flex-shrink:0}
    .queue-text{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}
    .queue-actions{display:flex;gap:2px;flex-shrink:0}
    .queue-action-btn{background:none;border:none;color:var(--muted);cursor:pointer;font-size:12px;padding:2px 4px;border-radius:3px}
    .queue-action-btn:disabled{opacity:.4;cursor:default}
    .queue-action-btn:hover{background:var(--hover);color:var(--text)}
    #bar{display:flex;flex-direction:column;gap:6px;padding:10px;border-top:1px solid var(--border);position:relative}
    #thumbs{display:flex;flex-wrap:wrap;gap:6px}
    .thumb{position:relative;width:52px;height:52px}
    .thumb img{width:52px;height:52px;object-fit:cover;border-radius:4px;border:1px solid var(--border-strong)}
    .thumb:has(.thumb-file){width:min(160px,100%);height:32px}
    .thumb .thumb-file{box-sizing:border-box;width:100%;height:32px;padding:0 10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:30px;border-radius:4px;border:1px solid var(--border-strong);font-size:11px;color:var(--muted);background:var(--code)}
    .thumb .del{position:absolute;top:-5px;right:-5px;width:16px;height:16px;border-radius:50%;background:var(--bad-bg);color:#fff;border:none;cursor:pointer;font-size:11px;line-height:16px;text-align:center;padding:0}
    #barrow{display:flex;gap:8px;align-items:flex-end}
    #input{flex:1;padding:8px 10px;background:var(--raised);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;font-family:inherit;font-size:13px;resize:none;min-height:36px;max-height:320px}
    #input:focus{outline:1px solid var(--accent);border-color:var(--accent)}
    #attach{padding:7px 10px;background:var(--raised);color:var(--muted);border:1px solid var(--border-strong);border-radius:4px;cursor:pointer;font-size:16px;line-height:1}
    #attach:hover{color:var(--text)}
    #send{padding:7px 14px;background:var(--primary);color:var(--on-primary);border:none;border-radius:4px;cursor:pointer;white-space:nowrap;min-width:60px}
    #send:hover{background:var(--primary-hover)}
    #send.stop{background:var(--bad-bg);border:1px solid transparent}
    #send.interrupt{background:var(--primary);border:1px solid var(--primary)}
    .completed-cmd{display:flex;align-items:flex-start;gap:6px;padding:4px 8px;font-size:12px;opacity:.7;align-self:flex-start}
    .completed-cmd .cmd-icon{color:var(--good);font-size:13px;flex-shrink:0;margin-top:1px}
    .completed-cmd code{font-family:var(--mono);font-size:11px;background:var(--code);padding:3px 8px;border-radius:3px;word-break:break-all;white-space:pre-wrap}
    #send.stop:hover{opacity:.85}
    #log.hidden,#bar.hidden{display:none}
`;

/** The page layout, and styles added after the shared ones. The body must keep every element id the scripts use. */
export interface ChatSurfaceSkin {
	body: string;
	styles: string;
}

export function buildChatSurfaceHtml(page: PageResources, surface: TarsChatSurface, skin: ChatSurfaceSkin): string {
	const source = page.cspSource;
	return `<!doctype html>
<html>
<head>
  <meta charset="utf-8"/>
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src ${source}; style-src ${source} 'unsafe-inline'; img-src ${source} data:; font-src ${source};">
  <style>${CHAT_SURFACE_STYLES}${skin.styles}
  </style>
</head>
${skin.body}
${SCRIPTS[surface].map(name => `<script src="${page.mediaUri(`${name}.js`)}"></script>`).join("\n")}
</html>`;
}
