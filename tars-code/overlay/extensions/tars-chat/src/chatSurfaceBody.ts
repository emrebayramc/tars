import { randomBytes } from "node:crypto";
import * as vscode from "vscode";

import { buildChatSurfaceBody } from "./chatSurfaceMarkup";

export { buildChatSurfaceBody } from "./chatSurfaceMarkup";

import { buildChatSurfaceScripts, type TarsChatSurface, type TarsChatSurfaceScriptUris } from "./chatSurfaceScripts";

export { buildChatSurfaceScripts } from "./chatSurfaceScripts";
export type { TarsChatSurface, TarsChatSurfaceScriptUris } from "./chatSurfaceScripts";

const CHAT_SURFACE_STYLES = `
    *{box-sizing:border-box;margin:0;padding:0}
    body{font-family:var(--vscode-font-family);font-size:13px;height:100vh;display:flex;flex-direction:column;background:var(--vscode-editor-background);color:var(--vscode-editor-foreground)}
    #banner{display:none;align-items:center;gap:10px;padding:10px 14px;background:var(--vscode-inputValidation-warningBackground,#3a2a00);border-bottom:1px solid var(--vscode-inputValidation-warningBorder,#b89500);font-size:12px}
    #banner button{padding:4px 10px;background:var(--vscode-button-background);color:var(--vscode-button-foreground);border:none;border-radius:3px;cursor:pointer;font-size:12px}
    #log{flex:1;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:10px;user-select:text;-webkit-user-select:text;cursor:text;outline:none}
    #log:focus{outline:1px solid var(--vscode-focusBorder)}
    #llmRequestsBtn,.llm-request-button{display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;flex:0 0 28px;padding:0;border:0;border-radius:4px;background:transparent;color:var(--vscode-descriptionForeground);cursor:pointer;vertical-align:middle}
    #llmRequestsBtn:hover,.llm-request-button:hover{background:var(--vscode-toolbar-hoverBackground);color:var(--vscode-foreground)}
    #llmRequestsBtn:focus-visible,.llm-request-button:focus-visible{outline:1px solid var(--vscode-focusBorder)}
    .user .llm-request-button{color:inherit}
    .msg{padding:9px 13px;border-radius:8px;max-width:92%;line-height:1.45;word-break:break-word}
    .user{background:var(--vscode-button-background);color:var(--vscode-button-foreground);align-self:flex-end}
    .assistant{background:var(--vscode-input-background);border:1px solid var(--vscode-input-border,#3c3c3c);align-self:flex-start}
    .chat-image{display:block;max-width:960px;min-height:32px;margin:8px 0;overflow-wrap:anywhere}
    .chat-image img,.chat-remote-image{display:block;max-width:100%;height:auto}
    .chat-image a{display:inline-block;max-width:100%}
    .chat-image a:has(img){cursor:zoom-in}
    .chat-image-status{color:var(--vscode-descriptionForeground)}
    .chat-image-error{color:var(--vscode-errorForeground,#f48771);margin-right:6px}
    .chat-image-retry{width:28px;height:28px;margin-right:6px;border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;background:var(--vscode-button-secondaryBackground);color:var(--vscode-button-secondaryForeground);cursor:pointer;vertical-align:middle}
    .chat-image-retry:hover{background:var(--vscode-button-secondaryHoverBackground)}
    .tool-approval-control{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:10px;padding-top:8px;border-top:1px solid var(--vscode-widget-border,rgba(128,128,128,.35))}
    .tool-approval-label{flex-basis:100%;font-size:11px;color:var(--vscode-descriptionForeground)}
    .tool-approval-btn{padding:5px 10px;background:var(--vscode-button-background);color:var(--vscode-button-foreground);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600}
    .tool-approval-btn:hover{background:var(--vscode-button-hoverBackground)}
    .tool-approval-btn.secondary{background:var(--vscode-button-secondaryBackground,#3c3c3c);color:var(--vscode-button-secondaryForeground,#ccc)}
    .tool-approval-btn.secondary:hover{background:var(--vscode-button-secondaryHoverBackground,#505050)}
    .next-action-control{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px;padding-top:8px;border-top:1px solid var(--vscode-widget-border,rgba(128,128,128,.35))}
    .next-action-button{flex:0 0 auto;max-width:100%;padding:5px 10px;background:var(--vscode-button-background);color:var(--vscode-button-foreground);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600;white-space:nowrap;text-align:center}
    .next-action-button:hover:not(:disabled){background:var(--vscode-button-hoverBackground)}
    .next-action-button:disabled{opacity:.55;cursor:default}
    .progress-block{background:transparent;align-self:flex-start;padding:4px 6px;max-width:92%;display:flex;flex-direction:column;gap:2px}
    .server-load-hint{font-size:11px;line-height:1.35;color:var(--vscode-descriptionForeground);opacity:.92;padding:2px 6px 4px;border-bottom:1px dashed var(--vscode-widget-border,rgba(128,128,128,.35));margin-bottom:2px;max-width:100%;word-break:break-word}
    .turn-evidence{align-self:stretch;max-width:96%;margin:6px 0;font-size:11.5px;border:1px solid var(--vscode-widget-border,rgba(128,128,128,.35));border-radius:6px;padding:6px 8px;background:var(--vscode-editor-inactiveSelectionBackground,rgba(128,128,128,.12))}
    .turn-evidence summary{cursor:pointer;font-weight:600;color:var(--vscode-descriptionForeground)}
    .turn-evidence-round{margin-top:8px}
    .turn-evidence-label{opacity:.85;margin-bottom:2px}
    .turn-evidence-pre{white-space:pre-wrap;word-break:break-word;margin:0;max-height:240px;overflow:auto;font-family:var(--vscode-editor-font-family,monospace);font-size:11px}
    .thinking{opacity:.8;font-style:italic;animation:pulse 1.5s ease-in-out infinite}
    .reasoning-stream{align-self:flex-start;max-width:96%;margin:4px 0;font-size:11.5px;border:1px solid var(--vscode-widget-border,rgba(128,128,128,.35));border-radius:6px;padding:4px 8px;background:var(--vscode-editor-inactiveSelectionBackground,rgba(128,128,128,.08))}
    .reasoning-stream summary{cursor:pointer;font-weight:600;color:var(--vscode-descriptionForeground);font-size:11px}
    .reasoning-stream-body{white-space:pre-wrap;word-break:break-word;margin:6px 0 0;font-family:var(--vscode-editor-font-family,monospace);font-size:11px;line-height:1.35;max-height:220px;overflow:auto;color:var(--vscode-descriptionForeground)}
    .streaming::after{content:'\\25AE';animation:blink 0.8s step-end infinite;margin-left:2px;opacity:.7}
    @keyframes blink{50%{opacity:0}}
    .error{background:var(--vscode-inputValidation-errorBackground,#5a1d1d);border:1px solid var(--vscode-inputValidation-errorBorder,#be1100);align-self:flex-start;white-space:pre-wrap;font-family:var(--vscode-editor-font-family,monospace);font-size:12px;max-width:100%;overflow-x:auto;word-break:break-word}
    .cancelled{opacity:.5;font-style:italic;align-self:flex-start;font-size:11.5px;padding:2px 6px}
    .stale-turn-hint{align-self:flex-start;max-width:92%;font-size:12px;line-height:1.45;color:var(--vscode-descriptionForeground);padding:8px 12px;border:1px dashed var(--vscode-widget-border,rgba(128,128,128,.45));border-radius:8px;background:var(--vscode-editor-inactiveSelectionBackground,rgba(128,128,128,.1))}
    .stale-turn-actions{display:flex;gap:8px;margin-top:8px}
    .stale-turn-btn{padding:4px 10px;background:var(--vscode-button-background);color:var(--vscode-button-foreground);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600}
    .stale-turn-btn:hover{background:var(--vscode-button-hoverBackground)}
    .history-divider{text-align:center;font-size:11px;color:var(--vscode-descriptionForeground);opacity:.5;padding:4px 0 8px}
    #topbar{display:flex;align-items:center;gap:8px;padding:6px 10px;border-bottom:1px solid var(--vscode-panel-border);flex-shrink:0}
    #openEditorChatBtn{padding:4px 10px;background:var(--vscode-button-secondaryBackground,#3c3c3c);color:var(--vscode-button-secondaryForeground,#ccc);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600;white-space:nowrap}
    #openEditorChatBtn:hover{background:var(--vscode-button-background);color:var(--vscode-button-foreground)}
    .chat-main #openEditorChatBtn{display:none}
    .chat-main #topbar,.chat-main #sessionIdBar,.chat-main #tabbar,.chat-main #taskWidget,.chat-main #contextWidget{display:none}
    #repositoryBar{display:none;align-items:center;justify-content:space-between;gap:10px;padding:6px 12px;border-bottom:1px solid var(--vscode-panel-border);flex-shrink:0;background:var(--vscode-sideBarSectionHeader-background,rgba(255,255,255,.03))}
    #repositoryBar[data-visible="true"]{display:flex}
    #repositoryBarLabel{font-size:12px;font-weight:600;color:var(--vscode-foreground);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #repositoryBarActions{display:flex;align-items:center;gap:6px;flex-shrink:0}
    #repositoryPullRequests{display:flex;align-items:center;gap:4px}
    .repository-pr{display:flex;align-items:center;gap:2px;font-family:var(--vscode-editor-font-family,monospace);font-size:11px;color:var(--vscode-descriptionForeground)}
    .repository-pr-review{width:22px;height:22px;padding:0;border:none;border-radius:4px;background:transparent;color:var(--vscode-descriptionForeground);cursor:pointer;font-size:13px;line-height:1}
    .repository-pr-review:hover{background:var(--vscode-toolbar-hoverBackground,rgba(255,255,255,.12));color:var(--vscode-foreground)}
    .pr-review-actions{align-self:flex-start;display:flex;flex-direction:column;gap:8px;max-width:92%;padding:10px 12px;border:1px solid var(--vscode-widget-border,rgba(128,128,128,.35));border-radius:8px;background:var(--vscode-input-background)}
    .pr-review-actions-title{font-size:12px;font-weight:600}
    .pr-review-actions-buttons{display:flex;gap:6px;flex-wrap:wrap}
    .pr-review-action{padding:5px 10px;border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;background:var(--vscode-button-secondaryBackground,#3c3c3c);color:var(--vscode-button-secondaryForeground,#ccc);cursor:pointer;font-size:12px}
    .pr-review-action:hover{background:var(--vscode-button-background);color:var(--vscode-button-foreground)}
    .pr-review-action:disabled{opacity:.55;cursor:default}
    #repositoryOpenFileBtn,#repositoryTerminalBtn{padding:3px 9px;background:var(--vscode-button-secondaryBackground,#3c3c3c);color:var(--vscode-button-secondaryForeground,#ccc);border:none;border-radius:4px;cursor:pointer;font-size:11px;font-weight:600;white-space:nowrap}
    #repositoryOpenFileBtn:hover,#repositoryTerminalBtn:hover{background:var(--vscode-button-background);color:var(--vscode-button-foreground)}
    .sidebar-dashboard #repositoryBar{display:none!important}
    .sidebar-dashboard #tabbar{display:none}
    .sidebar-dashboard #sessionIdBar{align-items:flex-start}
    .sidebar-dashboard #taskWidget .tw-list{max-height:260px}
    .sidebar-dashboard #contextWidget .ctw-list{max-height:320px}
    #backendBar{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 12px;border-bottom:1px solid var(--vscode-panel-border);font-size:12px;font-weight:600;flex-shrink:0}
    #repositoryList{display:flex;flex-direction:column;gap:8px;padding:8px 10px;border-bottom:1px solid var(--vscode-panel-border);flex:1;min-height:0;overflow-y:auto}
    .repository-group{flex:0 0 auto;border:1px solid var(--vscode-widget-border,rgba(128,128,128,.35));border-radius:6px;overflow:hidden;background:var(--vscode-sideBarSectionHeader-background,rgba(255,255,255,.03))}
    .repository-group.active{border-color:var(--vscode-focusBorder)}
    .repository-header{display:flex;align-items:center;gap:2px;padding:3px 4px;background:var(--vscode-editor-inactiveSelectionBackground,rgba(128,128,128,.08))}
    .repository-toggle,.repository-select,.repository-new-session,.repository-session{border:none;background:transparent;color:var(--vscode-foreground);font-family:inherit;text-align:left;cursor:pointer}
    .repository-toggle{width:22px;height:24px;flex-shrink:0;border-radius:4px;text-align:center;font-size:11px;line-height:1;color:var(--vscode-descriptionForeground)}
    .repository-select{flex:1;padding:4px 6px;font-size:12px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .repository-new-session{width:24px;height:24px;border-radius:4px;text-align:center;font-size:16px;line-height:1}
    .repository-new-session:disabled{opacity:.45;cursor:default}
    .repository-toggle:hover,.repository-new-session:hover,.repository-select:hover,.repository-session:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06))}
    .repository-visibility{width:100%;padding:6px 8px;border:0;background:transparent;color:var(--vscode-textLink-foreground);font-family:inherit;text-align:left;cursor:pointer}
    .repository-visibility:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06))}
    .repository-group.hidden-repository{opacity:.65}
    .repository-remove{flex-shrink:0;width:22px;height:22px;padding:0;border:none;border-radius:4px;background:transparent;color:var(--vscode-descriptionForeground);font-family:inherit;font-size:11px;line-height:1;cursor:pointer;opacity:0}
    .repository-dismiss{opacity:.75}
    .repository-header:hover .repository-remove,.repository-remove:focus-visible{opacity:1}
    .repository-remove:hover{background:var(--vscode-toolbar-hoverBackground,rgba(255,255,255,.12));color:var(--vscode-errorForeground,#f14c4c)}
    .repository-add{flex:0 0 auto;padding:6px 8px;border:1px dashed var(--vscode-widget-border,rgba(128,128,128,.35));border-radius:6px;background:transparent;color:var(--vscode-descriptionForeground);font-family:inherit;font-size:12px;text-align:center;cursor:pointer}
    .repository-add:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06));color:var(--vscode-foreground)}
    .repository-sessions{display:flex;flex-direction:column;padding:2px}
    .repository-group.collapsed .repository-sessions{display:none}
    .repository-session-row{display:flex;align-items:center;gap:2px;border-radius:3px}
    .repository-session-row:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06))}
    .repository-session-row.active{background:var(--vscode-list-activeSelectionBackground)}
    .repository-session{flex:1;min-width:0;padding:4px 8px;border-radius:3px;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--vscode-descriptionForeground)}
    .repository-session-row.active .repository-session{color:var(--vscode-list-activeSelectionForeground)}
    .repository-session-action{flex-shrink:0;width:22px;height:22px;padding:0;border:none;border-radius:3px;background:transparent;color:var(--vscode-descriptionForeground);font-family:inherit;font-size:11px;line-height:1;cursor:pointer;opacity:0}
    .repository-session-row:hover .repository-session-action,.repository-session-action:focus-visible{opacity:1}
    .repository-session-action:hover{background:var(--vscode-toolbar-hoverBackground,rgba(255,255,255,.12));color:var(--vscode-foreground)}
    .repository-session-action.danger:hover{color:var(--vscode-errorForeground,#f14c4c)}
    .repository-session-action.copied{opacity:1;color:var(--vscode-charts-green,#89d185)}
    .repository-empty{padding:8px 4px;color:var(--vscode-descriptionForeground);font-size:12px}
    .activity-dot{flex-shrink:0;width:7px;height:7px;margin:0 4px;border-radius:50%;background:var(--vscode-charts-blue,#3794ff);animation:tars-activity-pulse 1.2s ease-in-out infinite}
    @keyframes tars-activity-pulse{0%,100%{opacity:.25;transform:scale(.75)}50%{opacity:1;transform:scale(1)}}
    .repository-group.busy{border-color:var(--vscode-charts-blue,#3794ff)}
    .repository-session-row.busy .repository-session{color:var(--vscode-foreground)}
    .repository-load-more{display:block;width:calc(100% - 12px);margin:2px 6px 6px;padding:4px;border:0;border-radius:3px;background:transparent;color:var(--vscode-textLink-foreground);font-family:inherit;font-size:12px;cursor:pointer}
    .repository-load-more:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06))}
    .repository-load-more:disabled{opacity:.65;cursor:default}
    @media (prefers-reduced-motion:reduce){.activity-dot{animation:none;opacity:1}}
    #sessionDetails{flex-shrink:0;border-top:1px solid var(--vscode-panel-border);display:flex;flex-direction:column;min-height:0;max-height:48vh}
    #sessionDetailsToggle{display:flex;align-items:center;gap:8px;width:100%;padding:6px 10px;border:none;border-bottom:1px solid var(--vscode-panel-border);background:var(--vscode-sideBarSectionHeader-background,rgba(255,255,255,.03));color:var(--vscode-foreground);font-family:inherit;cursor:pointer;text-align:left}
    #sessionDetailsToggle:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06))}
    .session-details-chevron{width:12px;flex-shrink:0;font-size:10px;color:var(--vscode-descriptionForeground)}
    #sessionDetails:not(.collapsed) .session-details-chevron{transform:rotate(90deg)}
    .session-details-title{font-size:10px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--vscode-descriptionForeground);flex-shrink:0}
    #sessionDetailsPreview{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-family:var(--vscode-editor-font-family,monospace);font-size:11px;color:var(--vscode-descriptionForeground)}
    #sessionDetailsBody{overflow-y:auto;min-height:0}
    #sessionDetails.collapsed #sessionDetailsBody{display:none}
    #sessionDetails.collapsed{max-height:none}
    #newChatBtn{padding:4px 10px;background:var(--vscode-button-background);color:var(--vscode-button-foreground);border:none;border-radius:4px;cursor:pointer;font-size:12px;font-weight:600;white-space:nowrap}
    #newChatBtn:hover{background:var(--vscode-button-hoverBackground)}
    #sessionSelect{flex:1;padding:4px 8px;background:var(--vscode-input-background);color:var(--vscode-input-foreground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;font-family:inherit;font-size:12px;min-width:0}
    #sessionSelect:focus{outline:1px solid var(--vscode-focusBorder);border-color:var(--vscode-focusBorder)}
    #sessionIdBar{display:flex;align-items:center;gap:8px;padding:4px 10px;border-bottom:1px solid var(--vscode-panel-border);flex-shrink:0;background:var(--vscode-editor-inactiveSelectionBackground,rgba(128,128,128,.08))}
    #sessionIdBar .session-id-label{color:var(--vscode-descriptionForeground);text-transform:uppercase;letter-spacing:.04em;font-weight:600;font-size:10px;flex-shrink:0}
    #sessionIdText{font-family:var(--vscode-editor-font-family,monospace);font-size:11px;color:var(--vscode-editor-foreground);user-select:all;word-break:break-all;cursor:text;flex:1;min-width:0}
    #sessionIdBar.copy-flash #sessionIdText,#sessionIdBar.copy-flash #sessionIdCopyBtn{color:var(--vscode-charts-green,#89d185);border-color:var(--vscode-charts-green,#89d185)}
    #sessionIdCopyBtn{flex-shrink:0;width:28px;height:28px;padding:0;border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;background:var(--vscode-input-background);color:var(--vscode-descriptionForeground);cursor:pointer;font-size:15px;line-height:1;display:flex;align-items:center;justify-content:center}
    #sessionIdCopyBtn:hover:not(:disabled){color:var(--vscode-editor-foreground);border-color:var(--vscode-focusBorder);background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06))}
    #sessionIdCopyBtn:disabled{opacity:.35;cursor:default}
    #tabbar{display:flex;align-items:center;gap:2px;padding:2px 6px;border-bottom:1px solid var(--vscode-panel-border);flex-shrink:0;overflow-x:auto;scrollbar-width:none}
    #tabbar::-webkit-scrollbar{display:none}
    #taskWidget{flex-shrink:0;border-bottom:1px solid var(--vscode-panel-border);background:var(--vscode-sideBarSectionHeader-background,rgba(255,255,255,.03));font-size:11px;color:var(--vscode-foreground)}
    #taskWidget[hidden]{display:none}
    #taskWidget .tw-header{display:flex;align-items:center;justify-content:space-between;padding:6px 10px;cursor:pointer;user-select:none;font-weight:600;letter-spacing:.02em}
    #taskWidget .tw-title{display:flex;align-items:center;gap:6px;text-transform:uppercase;font-size:10px;color:var(--vscode-descriptionForeground)}
    #taskWidget .tw-counts{font-size:10px;color:var(--vscode-descriptionForeground);font-weight:500}
    #taskWidget .tw-list{padding:2px 10px 8px;display:flex;flex-direction:column;gap:2px;max-height:180px;overflow-y:auto}
    #taskWidget.collapsed .tw-list{display:none}
    #taskWidget .tw-item{display:flex;align-items:flex-start;gap:6px;padding:2px 0;line-height:1.4}
    #taskWidget .tw-icon{flex-shrink:0;width:14px;text-align:center;font-family:var(--vscode-editor-font-family,monospace)}
    #taskWidget .tw-desc{flex:1;word-break:break-word}
    #taskWidget .tw-item.completed .tw-desc{color:var(--vscode-descriptionForeground);text-decoration:line-through;opacity:.7}
    #taskWidget .tw-item.cancelled .tw-desc{color:var(--vscode-descriptionForeground);text-decoration:line-through;opacity:.5}
    #taskWidget .tw-item.in_progress .tw-icon{color:var(--vscode-charts-blue,#3794ff)}
    #taskWidget .tw-item.completed .tw-icon{color:var(--vscode-testing-iconPassed,#73c991)}
    #taskWidget .tw-item.cancelled .tw-icon{color:var(--vscode-descriptionForeground)}
    #taskWidget .tw-item.pending .tw-icon{color:var(--vscode-descriptionForeground)}
    #taskWidget .tw-chev{display:inline-block;width:10px;text-align:center;font-size:10px;color:var(--vscode-descriptionForeground)}
    #contextWidget{flex-shrink:0;border-bottom:1px solid var(--vscode-panel-border);background:var(--vscode-editor-inactiveSelectionBackground,rgba(128,128,128,.08));font-size:11px;color:var(--vscode-foreground)}
    #contextWidget[hidden]{display:none}
    #contextWidget .ctw-header{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:6px 10px;cursor:pointer;user-select:none;font-weight:600;letter-spacing:.02em}
    #contextWidget .ctw-title{display:flex;align-items:center;gap:6px;text-transform:uppercase;font-size:10px;color:var(--vscode-descriptionForeground);flex-shrink:0}
    #contextWidget .ctw-counts{font-size:10px;color:var(--vscode-descriptionForeground);font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #contextWidget .ctw-list{padding:2px 10px 8px;display:flex;flex-direction:column;gap:4px;max-height:220px;overflow-y:auto}
    #contextWidget.collapsed .ctw-list{display:none}
    #contextWidget .ctw-stats{font-size:10px;color:var(--vscode-descriptionForeground);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #contextWidget .ctw-row{display:grid;grid-template-columns:minmax(78px,1fr) 2fr minmax(34px,auto);align-items:center;gap:8px;line-height:1.3}
    #contextWidget .ctw-label{color:var(--vscode-descriptionForeground);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #contextWidget .ctw-bar{height:5px;border-radius:999px;background:var(--vscode-input-background,rgba(128,128,128,.18));overflow:hidden}
    #contextWidget .ctw-fill{display:block;height:100%;border-radius:999px;background:var(--vscode-charts-blue,#3794ff)}
    #contextWidget .ctw-value{font-family:var(--vscode-editor-font-family,monospace);font-size:10px;color:var(--vscode-descriptionForeground);text-align:right}
    #contextWidget .ctw-chev{display:inline-block;width:10px;text-align:center;font-size:10px;color:var(--vscode-descriptionForeground)}
    .tab{display:flex;align-items:center;gap:4px;padding:4px 8px;font-size:11px;border-radius:4px 4px 0 0;cursor:pointer;white-space:nowrap;color:var(--vscode-descriptionForeground);border:1px solid transparent;border-bottom:none;max-width:160px}
    .tab:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.04));color:var(--vscode-editor-foreground)}
    .tab.active{background:var(--vscode-editor-background);color:var(--vscode-editor-foreground);border-color:var(--vscode-panel-border)}
    .tab-title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .tab.has-update .tab-title::after{content:'\\2022';color:var(--vscode-notificationsInfoIcon-foreground,#3794ff);margin-left:4px;font-size:14px;line-height:1;vertical-align:middle}
    .tab-close{width:16px;height:16px;display:flex;align-items:center;justify-content:center;border-radius:3px;border:none;background:none;color:var(--vscode-descriptionForeground);cursor:pointer;font-size:12px;line-height:1;padding:0;flex-shrink:0;opacity:0;transition:opacity .1s}
    .tab:hover .tab-close,.tab.active .tab-close{opacity:.6}
    .tab-close:hover{opacity:1!important;background:var(--vscode-list-hoverBackground,rgba(255,255,255,.1))}
    #exportBtn,#importBtn,#renameBtn,#deleteBtn{padding:4px 8px;background:transparent;color:var(--vscode-descriptionForeground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;cursor:pointer;font-size:14px;line-height:1}
    #exportBtn:hover,#importBtn:hover,#renameBtn:hover{color:var(--vscode-editor-foreground);border-color:var(--vscode-focusBorder)}
    #deleteBtn:hover{color:var(--vscode-inputValidation-errorForeground,#f48771);border-color:var(--vscode-inputValidation-errorBorder,#be1100)}
    .assistant p{margin:0 0 2px 0}.assistant p:last-child{margin-bottom:0}
    .assistant h1,.assistant h2,.assistant h3,.assistant h4{margin:6px 0 2px;font-weight:600}.assistant h1{font-size:16px}.assistant h2{font-size:14px}.assistant h3{font-size:13px}
    .assistant ul,.assistant ol{margin:0 0 2px 18px}.assistant li{margin:0}.assistant li p{margin:0}
    .assistant code{font-family:var(--vscode-editor-font-family,monospace);font-size:12px;background:var(--vscode-textCodeBlock-background,rgba(255,255,255,.06));padding:1px 5px;border-radius:3px}
    .assistant code.inline-path-link{cursor:pointer;color:var(--vscode-textLink-foreground,#3794ff)}
    .assistant code.inline-path-link:hover{text-decoration:underline;background:var(--vscode-list-hoverBackground,rgba(255,255,255,.1))}
    .assistant pre{margin:8px 0;position:relative}.assistant pre code{display:block;padding:10px 12px;border-radius:6px;overflow-x:auto;white-space:pre;background:var(--vscode-textCodeBlock-background,rgba(255,255,255,.06))}
    .code-actions{position:absolute;top:6px;right:6px;display:flex;gap:4px;opacity:0;transition:opacity .15s}
    .assistant pre:hover .code-actions{opacity:1}
    .copy-btn,.apply-btn{padding:3px 8px;font-size:11px;background:var(--vscode-button-secondaryBackground,#3c3c3c);color:var(--vscode-button-secondaryForeground,#ccc);border:none;border-radius:3px;cursor:pointer}
    .copy-btn:hover,.apply-btn:hover{background:var(--vscode-button-background);color:var(--vscode-button-foreground)}
    .apply-btn{background:var(--vscode-button-background);color:var(--vscode-button-foreground)}
    .apply-btn:disabled{opacity:.5;cursor:default}
    .code-ref-header{display:flex;align-items:center;gap:6px;padding:4px 10px;font-size:11px;background:var(--vscode-editorWidget-background,#252526);border:1px solid var(--vscode-input-border,#3c3c3c);border-bottom:none;border-radius:4px 4px 0 0;color:var(--vscode-textLink-foreground,#3794ff);font-family:var(--vscode-editor-font-family,monospace);user-select:none}
    .code-ref-header:hover{background:var(--vscode-list-hoverBackground,#2a2d2e);text-decoration:underline}
    .code-ref-icon{opacity:.8;font-size:10px}
    .code-ref-path{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .code-ref-lines{opacity:.7;font-size:10px}
    .code-ref-header + pre{margin-top:0;border-top-left-radius:0;border-top-right-radius:0}
    #modePicker{padding:4px 6px;font-size:11px;background:var(--vscode-input-background,#3c3c3c);color:var(--vscode-input-foreground,#cccccc);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:3px;cursor:pointer;height:26px}
    #modePicker:hover{border-color:var(--vscode-focusBorder,#007acc)}
    #modePicker[data-mode="plan"]{color:var(--vscode-charts-yellow,#d7ba7d)}
    #modePicker[data-mode="investigate"]{color:var(--vscode-charts-blue,#3794ff)}
    #modePicker[data-mode="video"]{color:var(--vscode-charts-purple,#b180d7)}
    .assistant strong{font-weight:600}.assistant em{font-style:italic}
    .assistant a{color:var(--vscode-textLink-foreground,#3794ff);text-decoration:none}.assistant a:hover{text-decoration:underline}
    .assistant blockquote{border-left:3px solid var(--vscode-input-border,#3c3c3c);margin:6px 0;padding:4px 12px;opacity:.85}
    .assistant hr{border:none;border-top:1px solid var(--vscode-input-border,#3c3c3c);margin:10px 0}
    .assistant table{border-collapse:collapse;margin:8px 0;font-size:12px}.assistant th,.assistant td{border:1px solid var(--vscode-input-border,#3c3c3c);padding:4px 8px}.assistant th{background:var(--vscode-textCodeBlock-background,rgba(255,255,255,.06));font-weight:600}
    .action-row{display:flex;align-items:center;gap:6px;padding:3px 8px;font-size:12px;color:var(--vscode-descriptionForeground);align-self:flex-start;cursor:pointer;border-radius:4px;transition:background .1s}
    .action-row:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.04))}
    .action-row .action-icon{font-size:13px;flex-shrink:0;width:16px;text-align:center}
    .action-row .action-text{font-family:var(--vscode-editor-font-family,monospace);font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .action-row.expanded .action-text{white-space:pre-wrap;overflow:visible;text-overflow:unset}
    .action-row.done .action-icon{color:var(--vscode-testing-iconPassed,#73c991)}
    .action-row.running .action-icon{color:var(--vscode-charts-yellow,#cca700);animation:pulse 1.2s ease-in-out infinite}
    .action-row.running .action-text::after{content:'';animation:dots 1.4s steps(4,end) infinite}
    @keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}
    @keyframes dots{0%{content:''}25%{content:'.'}50%{content:'..'}75%{content:'...'}}
    .msg-menu-trigger{position:absolute;top:4px;right:4px;width:24px;height:20px;background:none;border:none;color:var(--vscode-descriptionForeground);cursor:pointer;font-size:14px;line-height:20px;text-align:center;border-radius:3px;opacity:0;transition:opacity .1s}
    .msg:hover .msg-menu-trigger{opacity:.6}.msg-menu-trigger:hover{opacity:1!important;background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06))}
    .msg{position:relative}
    .turn-id-badge{display:inline-block;font-size:10px;font-family:var(--vscode-editor-font-family,monospace);opacity:.45;margin-right:6px;vertical-align:middle;cursor:default;user-select:all;-webkit-user-select:all}
    .user .turn-id-badge{float:right;margin-right:0;margin-left:6px}
    .ctx-menu{position:fixed;z-index:9999;background:var(--vscode-menu-background,#252526);border:1px solid var(--vscode-menu-border,#454545);border-radius:5px;padding:4px 0;min-width:160px;box-shadow:0 4px 12px rgba(0,0,0,.3)}
    .ctx-menu-item{padding:6px 16px;font-size:12px;cursor:pointer;display:flex;align-items:center;gap:8px;color:var(--vscode-menu-foreground,#ccc)}
    .ctx-menu-item:hover{background:var(--vscode-menu-selectionBackground,#094771);color:var(--vscode-menu-selectionForeground,#fff)}
    .ctx-menu-sep{height:1px;background:var(--vscode-menu-separatorBackground,#454545);margin:4px 0}
    .empty-state{display:flex;flex-direction:column;align-items:center;justify-content:center;flex:1;gap:10px;opacity:.4;padding:40px 20px;text-align:center}
    .empty-state .es-icon{font-size:36px;opacity:.5}
    .empty-state .es-title{font-size:14px;font-weight:600}
    .empty-state .es-hint{font-size:12px;color:var(--vscode-descriptionForeground)}
    .question-card{margin-top:8px;display:flex;flex-direction:column;gap:12px;background:var(--vscode-input-background);border:1px solid var(--vscode-focusBorder,#007acc);border-radius:8px;padding:12px 14px}
    .question-block{display:flex;flex-direction:column;gap:8px}
    .question-prompt{font-size:13px;font-weight:600;line-height:1.45;word-break:break-word}
    .question-options{display:flex;flex-direction:column;gap:6px}
    .question-option-btn{text-align:left;padding:8px 12px;background:var(--vscode-input-background);color:var(--vscode-editor-foreground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:6px;cursor:pointer;font-size:13px;line-height:1.4;transition:background .12s,border-color .12s}
    .question-option-scope{display:block;margin-top:2px;font-size:11px;color:var(--vscode-descriptionForeground);opacity:.85}
    .question-option-btn.selected .question-option-scope{color:inherit}
    .question-option-btn:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.08));border-color:var(--vscode-focusBorder,#007acc)}
    .question-option-btn.selected{background:var(--vscode-button-background);color:var(--vscode-button-foreground);border-color:var(--vscode-button-background)}
    .question-option-btn:disabled{cursor:default;opacity:.55}
    .question-actions{display:flex;gap:8px;flex-wrap:wrap}
    .question-submit-btn{padding:6px 16px;background:var(--vscode-button-background);color:var(--vscode-button-foreground);border:none;border-radius:4px;cursor:pointer;font-size:13px;font-weight:600}
    .question-submit-btn:hover{background:var(--vscode-button-hoverBackground)}
    .question-other-btn{padding:6px 14px;background:transparent;color:var(--vscode-descriptionForeground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;cursor:pointer;font-size:13px}
    .question-other-btn:hover{color:var(--vscode-editor-foreground)}
    .question-other-btn{align-self:flex-start}
    .question-other-input{width:100%;box-sizing:border-box;padding:6px 8px;background:var(--vscode-input-background);color:var(--vscode-input-foreground);border:1px solid var(--vscode-focusBorder,#007acc);border-radius:6px;font-family:inherit;font-size:13px;line-height:1.4;resize:vertical}
    .question-other-input:disabled{opacity:.7}
    .question-hint{font-size:12px;color:var(--vscode-errorForeground,#f48771)}
    .question-card.answered .question-option-btn:not(.selected){opacity:.4}
    .question-card.answered .question-other-btn{display:none}
    .question-card.answered .question-actions{display:none}
    #queue-indicator{padding:6px 10px;border-top:1px solid var(--vscode-panel-border);font-size:12px}
    .queue-header{color:var(--vscode-descriptionForeground);font-size:11px;font-weight:600;margin-bottom:4px}
    .queue-item{display:flex;align-items:center;gap:6px;padding:4px 6px;background:var(--vscode-input-background);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px}
    .queue-circle{width:8px;height:8px;border-radius:50%;border:1.5px solid var(--vscode-descriptionForeground);flex-shrink:0}
    .queue-text{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}
    .queue-actions{display:flex;gap:2px;flex-shrink:0}
    .queue-action-btn{background:none;border:none;color:var(--vscode-descriptionForeground);cursor:pointer;font-size:12px;padding:2px 4px;border-radius:3px}
    .queue-action-btn:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.08));color:var(--vscode-editor-foreground)}
    #bar{display:flex;flex-direction:column;gap:6px;padding:10px;border-top:1px solid var(--vscode-panel-border);position:relative}
    #thumbs{display:flex;flex-wrap:wrap;gap:6px}
    .thumb{position:relative;width:52px;height:52px}
    .thumb img{width:52px;height:52px;object-fit:cover;border-radius:4px;border:1px solid var(--vscode-input-border,#3c3c3c)}
    .thumb:has(.thumb-file){width:min(160px,100%);height:32px}
    .thumb .thumb-file{box-sizing:border-box;width:100%;height:32px;padding:0 10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:30px;border-radius:4px;border:1px solid var(--vscode-input-border,#3c3c3c);font-size:11px;color:var(--vscode-descriptionForeground);background:var(--vscode-textCodeBlock-background,rgba(255,255,255,.06))}
    .thumb .del{position:absolute;top:-5px;right:-5px;width:16px;height:16px;border-radius:50%;background:var(--vscode-inputValidation-errorBackground,#5a1d1d);color:#fff;border:none;cursor:pointer;font-size:11px;line-height:16px;text-align:center;padding:0}
    #refs{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:2px}
    .ref-chip{display:inline-flex;align-items:center;gap:4px;padding:3px 8px 3px 6px;background:var(--vscode-textCodeBlock-background,rgba(255,255,255,.06));border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;font-size:11px;max-width:100%}
    .ref-chip .ref-icon{flex-shrink:0;font-size:12px}
    .ref-chip .ref-label{font-family:var(--vscode-editor-font-family,monospace);font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--vscode-textLink-foreground,#3794ff)}
    .ref-chip .ref-del{flex-shrink:0;width:14px;height:14px;border-radius:50%;background:none;border:none;color:var(--vscode-descriptionForeground);cursor:pointer;font-size:10px;line-height:14px;text-align:center;padding:0;margin-left:2px}
    .ref-chip .ref-del:hover{background:var(--vscode-inputValidation-errorBackground,#5a1d1d);color:#fff}
    #barrow{display:flex;gap:8px;align-items:flex-end}
    #input{flex:1;padding:8px 10px;background:var(--vscode-input-background);color:var(--vscode-input-foreground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;font-family:inherit;font-size:13px;resize:none;min-height:36px;max-height:320px}
    #input:focus{outline:1px solid var(--vscode-focusBorder);border-color:var(--vscode-focusBorder)}
    #attach{padding:7px 10px;background:var(--vscode-input-background);color:var(--vscode-descriptionForeground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;cursor:pointer;font-size:16px;line-height:1}
    #attach:hover{color:var(--vscode-editor-foreground)}
    #send{padding:7px 14px;background:var(--vscode-button-background);color:var(--vscode-button-foreground);border:none;border-radius:4px;cursor:pointer;white-space:nowrap;min-width:60px}
    #send:hover{background:var(--vscode-button-hoverBackground)}
    #send.stop{background:var(--vscode-inputValidation-errorBackground,#5a1d1d);border:1px solid var(--vscode-inputValidation-errorBorder,#be1100)}
    #send.interrupt{background:var(--vscode-button-background);border:1px solid var(--vscode-button-background)}
    .completed-cmd{display:flex;align-items:flex-start;gap:6px;padding:4px 8px;font-size:12px;opacity:.7;align-self:flex-start}
    .completed-cmd .cmd-icon{color:var(--vscode-testing-iconPassed,#73c991);font-size:13px;flex-shrink:0;margin-top:1px}
    .completed-cmd code{font-family:var(--vscode-editor-font-family,monospace);font-size:11px;background:var(--vscode-textCodeBlock-background,rgba(255,255,255,.06));padding:3px 8px;border-radius:3px;word-break:break-all;white-space:pre-wrap}
    #send.stop:hover{opacity:.85}
    .char-counter{position:absolute;right:74px;bottom:6px;font-size:10px;color:var(--vscode-descriptionForeground);opacity:.7;pointer-events:none;font-variant-numeric:tabular-nums}
    .char-counter.over-limit{color:var(--vscode-inputValidation-errorForeground,#f44);opacity:1;font-weight:600}
    #settingsBtn{padding:7px 10px;background:var(--vscode-input-background);color:var(--vscode-descriptionForeground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;cursor:pointer;font-size:15px;line-height:1}
    #settingsBtn:hover{color:var(--vscode-editor-foreground)}
    #settingsPanel{display:none;flex:1;overflow-y:auto;padding:18px;flex-direction:column;gap:18px}
    #settingsPanel.visible{display:flex}
    #log.hidden,#bar.hidden{display:none}
    .settings-header{display:flex;justify-content:space-between;align-items:center}
    .settings-header h2{font-size:16px;font-weight:600;margin:0}
    .settings-close{background:none;border:none;color:var(--vscode-descriptionForeground);font-size:20px;cursor:pointer;padding:4px 8px}
    .settings-close:hover{color:var(--vscode-editor-foreground)}
    .settings-section{display:flex;flex-direction:column;gap:10px}
    .settings-section h3{font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.05em;opacity:.6;margin:0}
    .settings-field{display:flex;flex-direction:column;gap:3px}
    .settings-field label{font-size:12px;color:var(--vscode-descriptionForeground)}
    .settings-field input{padding:6px 10px;background:var(--vscode-input-background);color:var(--vscode-input-foreground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;font-family:inherit;font-size:13px}
    .settings-field input:focus{outline:1px solid var(--vscode-focusBorder);border-color:var(--vscode-focusBorder)}
    .settings-actions{display:flex;gap:8px;padding-top:6px}
    .settings-actions button{padding:7px 18px;border-radius:4px;cursor:pointer;font-size:13px;font-weight:600;border:none}
    #settingsSave{background:var(--vscode-button-background);color:var(--vscode-button-foreground)}
    #settingsSave:hover{background:var(--vscode-button-hoverBackground)}
    #settingsSave:disabled{opacity:.5;cursor:default}
    .settings-toast{font-size:12px;color:var(--vscode-charts-green,#89d185);opacity:0;transition:opacity .3s}
    .settings-toast.show{opacity:1}
    .pw-wrap{position:relative}
    .pw-wrap input{width:100%;padding-right:36px}
    .pw-toggle{position:absolute;right:6px;top:50%;transform:translateY(-50%);background:none;border:none;color:var(--vscode-descriptionForeground);cursor:pointer;font-size:12px;padding:2px 4px}
    .pw-toggle:hover{color:var(--vscode-editor-foreground)}
    .rules-help{font-size:11px;color:var(--vscode-descriptionForeground);line-height:1.5;margin:0}
    .rules-textarea{width:100%;min-height:140px;padding:8px 10px;background:var(--vscode-input-background);color:var(--vscode-input-foreground);border:1px solid var(--vscode-input-border,#3c3c3c);border-radius:4px;font-family:var(--vscode-editor-font-family,monospace);font-size:12px;resize:vertical;box-sizing:border-box}
    .rules-textarea:focus{outline:1px solid var(--vscode-focusBorder);border-color:var(--vscode-focusBorder)}
    .rules-row{display:flex;align-items:center;gap:8px;justify-content:space-between}
    .rules-btn{padding:5px 12px;font-size:12px;font-weight:500;cursor:pointer;border-radius:4px;border:1px solid var(--vscode-input-border,#3c3c3c);background:var(--vscode-input-background);color:var(--vscode-editor-foreground)}
    .rules-btn:hover{background:var(--vscode-list-hoverBackground,rgba(255,255,255,.06))}
    .rules-btn.primary{background:var(--vscode-button-background);color:var(--vscode-button-foreground);border-color:transparent}
    .rules-btn.primary:hover{background:var(--vscode-button-hoverBackground)}
    .rules-toast{font-size:11px;color:var(--vscode-charts-green,#89d185);opacity:0;transition:opacity .3s}
    .rules-toast.show{opacity:1}
`;

export function buildChatSurfaceHtml(surface: TarsChatSurface, uris: TarsChatSurfaceScriptUris, cspSource: string): string {
	const scripts = buildChatSurfaceScripts(surface, uris);
	return `<!doctype html>
<html>
<head>
  <meta charset="utf-8"/>
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${uris.nonce}' ${cspSource}; style-src ${cspSource} 'unsafe-inline'; img-src ${cspSource} data:; font-src ${cspSource};">
  <style>${CHAT_SURFACE_STYLES}
  </style>
</head>
${buildChatSurfaceBody(surface)}
  ${scripts}
</html>`;
}

export function buildChatSurfaceHtmlForWebview(
	webview: vscode.Webview,
	extensionUri: vscode.Uri,
	surface: TarsChatSurface,
): string {
	const questionCardUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "questionCard.js"));
	const scriptUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "chat.js"));
	const chatModuleUris = ["backendScopeCompatibility.js", "chatResourceSyntax.js", "chatArtifacts.js", "chatSessionUi.js", "backendQueueScope.js", "chatTurnFlow.js", "chatComposer.js", "chatDeliveryProgress.js", "chatCommentary.js", "chatMessages.js", "chatBackendScope.js", "chatSettings.js"]
		.map(name => String(webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", name))));
	const sessionLoadRefreshUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "sessionLoadRefresh.js"));
	const sessionPickerUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "sessionPicker.js"));
	const chatModesUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "chatModes.js"));
	const tabCacheDiagnosticsUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "tabCacheDiagnostics.js"));
	const tabSessionCacheUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "tabSessionCache.js"));
	const queuedMessagesUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "queuedMessages.js"));
	const usageWidgetUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "usageWidget.js"));
	const statusWidgetsUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "statusWidgets.js"));
	const objectiveTreeWidgetUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "objectiveTreeWidget.js"));
	const markedUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "marked.min.js"));
	const tarsSoundsUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "tarsSounds.js"));
	const liveTurnWatchdogUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "liveTurnWatchdog.js"));
	const nextActionControlsUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "nextActionControls.js"));
	const workspaceHubUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "workspaceHub.js"));
	const repositoryDeletionUiUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "repositoryDeletionUi.js"));
	const composerDraftUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "composerDraft.js"));
	const repositoryBarUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "repositoryBar.js"));
	const turnIdsUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "turnIds.js"));
	const turnInjectionUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", "turnInjection.js"));
	return buildChatSurfaceHtml(surface, {
		nonce: randomBytes(18).toString("hex"),
		chatModesUri: String(chatModesUri),
		tabCacheDiagnosticsUri: String(tabCacheDiagnosticsUri),
		tabSessionCacheUri: String(tabSessionCacheUri),
		queuedMessagesUri: String(queuedMessagesUri),
		liveTurnWatchdogUri: String(liveTurnWatchdogUri),
		markedUri: String(markedUri),
		nextActionControlsUri: String(nextActionControlsUri),
		questionCardUri: String(questionCardUri),
		repositoryBarUri: String(repositoryBarUri),
		scriptUri: String(scriptUri),
		chatModuleUris,
		sessionLoadRefreshUri: String(sessionLoadRefreshUri),
		sessionPickerUri: String(sessionPickerUri),
		turnIdsUri: String(turnIdsUri),
		turnInjectionUri: String(turnInjectionUri),
		usageWidgetUri: String(usageWidgetUri),
		statusWidgetsUri: String(statusWidgetsUri),
		objectiveTreeWidgetUri: String(objectiveTreeWidgetUri),
		workspaceHubUri: String(workspaceHubUri),
		repositoryDeletionUiUri: String(repositoryDeletionUiUri),
		composerDraftUri: String(composerDraftUri),
		tarsSoundsUri: String(tarsSoundsUri),
	}, webview.cspSource);
}
