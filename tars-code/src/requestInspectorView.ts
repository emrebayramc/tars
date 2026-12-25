import { requestInspectorIcon } from "./requestInspectorIcons";
import { requestInspectorJsonTreeScript } from "./requestInspectorJsonTree";

export function requestInspectorHtml(nonce: string): string {
  return `<!doctype html><html lang="en"><head>
  <meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style nonce="${nonce}">
    *{box-sizing:border-box}
    body{margin:0;height:100vh;display:flex;flex-direction:column;font:13px var(--vscode-font-family);color:var(--vscode-foreground);background:var(--vscode-editor-background);letter-spacing:0}
    header{padding:12px;border-bottom:1px solid var(--vscode-panel-border);flex-shrink:0}
    h1{font-size:14px;margin:0 0 10px;font-weight:600}
    .toolbar{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
    select{flex:1 1 200px;min-width:0;max-width:100%;height:30px;color:var(--vscode-dropdown-foreground);background:var(--vscode-dropdown-background);border:1px solid var(--vscode-dropdown-border);border-radius:4px;font:inherit}
    button{display:inline-flex;justify-content:center;align-items:center;flex:0 0 auto;width:30px;height:30px;border:0;border-radius:4px;background:transparent;color:var(--vscode-foreground);cursor:pointer}
    button:hover:not(:disabled){background:var(--vscode-toolbar-hoverBackground)}
    button:disabled{opacity:.4;cursor:default}
    button:focus-visible,select:focus-visible,input:focus-visible,pre:focus-visible,summary:focus-visible,#jsonTree:focus-visible{outline:1px solid var(--vscode-focusBorder);outline-offset:1px}
    #older{width:auto;padding:0 8px;font:inherit}
    label{display:flex;gap:5px;align-items:center;white-space:nowrap}
    #metadata{margin-top:10px;white-space:pre-wrap;overflow-wrap:anywhere;font:11px/1.5 var(--vscode-editor-font-family,monospace);color:var(--vscode-descriptionForeground)}
    #status{padding:10px 12px;color:var(--vscode-descriptionForeground);overflow-wrap:anywhere}
    #status.error{color:var(--vscode-errorForeground)}
    #captureFailures{flex-shrink:0;max-height:160px;overflow:auto;padding:10px 12px;white-space:pre-wrap;overflow-wrap:anywhere;color:var(--vscode-errorForeground);border-bottom:1px solid var(--vscode-panel-border)}
    pre{flex:1;min-height:0;margin:0;padding:12px;overflow:auto;white-space:pre;font:12px/1.5 var(--vscode-editor-font-family,monospace);tab-size:2}
    pre.wrap{white-space:pre-wrap;overflow-wrap:anywhere}
    .payload-toolbar{margin-top:10px}
    .view-tabs{display:flex;gap:2px;margin-right:6px}
    .view-tabs button{width:auto;padding:0 10px;border-radius:0;border-bottom:2px solid transparent;font:inherit}
    .view-tabs button[aria-selected="true"]{border-bottom-color:var(--vscode-focusBorder);font-weight:600}
    #jsonTree{flex:1;min-width:0;min-height:0;padding:12px;overflow:auto;font:12px/1.6 var(--vscode-editor-font-family,monospace)}
    .json-row,.json-closing{white-space:pre;min-height:21px}
    .json-row{padding-left:18px}
    summary.json-row{padding-left:0;cursor:pointer;list-style-position:inside}
    summary.json-row::marker{color:var(--vscode-descriptionForeground)}
    summary.json-row:hover{background:var(--vscode-list-hoverBackground)}
    .json-children{margin-left:18px;padding-left:5px;border-left:1px solid var(--vscode-tree-indentGuidesStroke,var(--vscode-panel-border))}
    .json-closing{padding-left:18px}
    .json-branch[open]>summary .json-preview{display:none}
    .json-type,.json-index,.json-preview{color:var(--vscode-descriptionForeground)}
    .json-key{color:var(--vscode-symbolIcon-propertyForeground,var(--vscode-foreground))}
    .json-string{color:var(--vscode-debugTokenExpression-string,var(--vscode-foreground))}
    .json-number{color:var(--vscode-debugTokenExpression-number,var(--vscode-foreground))}
    .json-boolean,.json-null{color:var(--vscode-debugTokenExpression-boolean,var(--vscode-foreground))}
    .json-text{flex:none;min-height:21px;padding:6px 18px;margin:0;font:inherit;white-space:pre}
    .wrap .json-row,.wrap .json-text{white-space:pre-wrap;overflow-wrap:anywhere}
    .json-error{color:var(--vscode-errorForeground);white-space:pre-wrap;overflow-wrap:anywhere}
    button.json-more{width:auto;height:28px;max-width:100%;padding:0 18px;color:var(--vscode-textLink-foreground);font:inherit}
    .json-original{margin-left:18px}
    .json-children>.json-type{padding-left:18px}
    [hidden]{display:none!important}
  </style></head><body>
  <header>
    <h1>LLM Requests</h1>
    <div class="toolbar">
      <select id="requests" aria-label="Captured request" disabled></select>
      <button id="refresh" title="Refresh requests" aria-label="Refresh requests">${requestInspectorIcon("refresh")}</button>
      <button id="copy" title="Copy exact payload" aria-label="Copy exact payload" disabled>${requestInspectorIcon("copy")}</button>
      <button id="download" title="Download exact payload" aria-label="Download exact payload" disabled>${requestInspectorIcon("download")}</button>
      <button id="older" hidden>Older requests</button>
    </div>
    <div class="toolbar payload-toolbar">
      <div class="view-tabs" role="tablist" aria-label="Payload view">
        <button id="treeTab" role="tab" aria-selected="true" aria-controls="jsonTree" type="button">JSON</button>
        <button id="rawTab" role="tab" aria-selected="false" aria-controls="payload" tabindex="-1" type="button">Raw</button>
      </div>
      <button id="expandAll" title="Expand all JSON children" aria-label="Expand all JSON children" disabled>${requestInspectorIcon("expandAll")}</button>
      <button id="collapseAll" title="Collapse all JSON children" aria-label="Collapse all JSON children" disabled>${requestInspectorIcon("collapseAll")}</button>
      <label><input id="wrap" type="checkbox" checked>Wrap</label>
    </div>
    <div id="metadata"></div>
  </header>
  <div id="captureFailures" role="alert" hidden></div>
  <div id="status" role="status">Loading requests...</div>
  <div id="jsonTree" class="wrap" role="tabpanel" aria-labelledby="treeTab" tabindex="0"></div>
  <pre id="payload" class="wrap" role="tabpanel" aria-labelledby="rawTab" tabindex="0" hidden></pre>
  <script nonce="${nonce}">${requestInspectorJsonTreeScript}</script>
  <script nonce="${nonce}">
    const api = acquireVsCodeApi();
    const requests = document.getElementById('requests');
    const payload = document.getElementById('payload');
    const metadata = document.getElementById('metadata');
    const captureFailures = document.getElementById('captureFailures');
    const status = document.getElementById('status');
    const copy = document.getElementById('copy');
    const download = document.getElementById('download');
    const refresh = document.getElementById('refresh');
    const older = document.getElementById('older');
    const jsonTree = document.getElementById('jsonTree');
    const treeTab = document.getElementById('treeTab');
    const rawTab = document.getElementById('rawTab');
    const expandAll = document.getElementById('expandAll');
    const collapseAll = document.getElementById('collapseAll');
    let view = 'tree';
    let treeReady = false;
    let treeError = '';
    const tree = window.createRequestJsonTree(jsonTree, function(expanding) {
      expandAll.disabled = !treeReady || view !== 'tree' || expanding;
      collapseAll.disabled = !treeReady || view !== 'tree';
      jsonTree.setAttribute('aria-busy', String(expanding));
    });
    let selected = '';
    let nextBefore = null;
    let records = [];
    let failures = [];
    function setStatus(text, error) {
      status.textContent = text;
      status.classList.toggle('error', !!error);
      status.hidden = !text;
    }
    function setView(next) {
      view = next;
      treeTab.setAttribute('aria-selected', String(view === 'tree'));
      rawTab.setAttribute('aria-selected', String(view === 'raw'));
      treeTab.tabIndex = view === 'tree' ? 0 : -1;
      rawTab.tabIndex = view === 'raw' ? 0 : -1;
      jsonTree.hidden = view !== 'tree';
      payload.hidden = view !== 'raw';
      tree.stopExpansion();
    }
    treeTab.addEventListener('click', () => setView('tree'));
    rawTab.addEventListener('click', () => setView('raw'));
    for (const tab of [treeTab, rawTab]) {
      tab.addEventListener('keydown', function(event) {
        if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
          event.preventDefault();
          setView(event.key === 'Home' ? 'tree' : event.key === 'End' ? 'raw' : view === 'tree' ? 'raw' : 'tree');
          (view === 'tree' ? treeTab : rawTab).focus();
        }
      });
    }
    expandAll.addEventListener('click', async function() {
      try { await tree.expandAll(); }
      catch (error) { setStatus(String(error), true); }
    });
    collapseAll.addEventListener('click', () => tree.collapseAll());
    function selectRequest(id) {
      selected = id;
      treeReady = false;
      treeError = '';
      tree.clear();
      payload.textContent = '';
      metadata.textContent = '';
      copy.disabled = download.disabled = true;
      api.postMessage({ type: 'select', id: id });
      if (id) setStatus('Loading payload...');
    }
    requests.addEventListener('change', () => selectRequest(requests.value));
    refresh.addEventListener('click', () => {
      refresh.disabled = true;
      older.disabled = true;
      api.postMessage({ type: 'refresh' });
    });
    older.addEventListener('click', () => {
      older.disabled = true;
      refresh.disabled = true;
      api.postMessage({ type: 'older', before: nextBefore });
    });
    copy.addEventListener('click', () => api.postMessage({ type: 'copy', id: selected }));
    download.addEventListener('click', () => api.postMessage({ type: 'download', id: selected }));
    document.getElementById('wrap').addEventListener('change', function(event) {
      payload.classList.toggle('wrap', event.target.checked);
      jsonTree.classList.toggle('wrap', event.target.checked);
    });
    window.addEventListener('message', event => {
      const message = event.data;
      if (message.type === 'records') {
        failures = message.append
          ? Array.from(new Map(failures.concat(message.captureFailures || []).map(failure => [JSON.stringify(failure), failure])).values())
          : (message.captureFailures || []);
        captureFailures.hidden = failures.length === 0;
        captureFailures.textContent = failures.map(failure => {
          const error = failure.capture_error || {};
          return 'Capture storage error | ' + (failure.captured_at || failure.id || '') + ' | '
            + (failure.model || failure.purpose) + '\\n'
            + (error.type || 'Storage error') + ': ' + (error.message || '');
        }).join('\\n\\n');
        records = message.append ? records.concat(message.records) : message.records;
        nextBefore = message.nextBefore;
        requests.replaceChildren();
        for (const record of records) {
          const option = document.createElement('option');
          option.value = record.id;
          option.textContent = new Date(record.captured_at).toLocaleTimeString() + ' | ' + record.model + ' | '
            + record.purpose + (record.agent ? ' (' + record.agent + ')' : '')
            + (record.turn_id != null ? ' | turn ' + record.turn_id : '')
            + (record.iteration != null ? ' | step ' + record.iteration : '')
            + (record.attempt != null ? ' | attempt ' + record.attempt : '');
          requests.appendChild(option);
        }
        requests.disabled = records.length === 0;
        refresh.disabled = older.disabled = false;
        older.hidden = nextBefore == null;
        if (!records.length) {
          selectRequest('');
          setStatus('No readable exact request payloads for this page.');
        } else if (records.some(record => record.id === selected)) {
          requests.value = selected;
          if (copy.disabled) selectRequest(selected);
        } else {
          requests.value = records[0].id;
          selectRequest(requests.value);
        }
      } else if (message.type === 'body' && message.id === selected) {
        const record = message.metadata;
        payload.textContent = message.body;
        try {
          tree.load(message.body);
          treeReady = true;
          treeError = '';
        } catch (error) {
          treeReady = false;
          treeError = String(error);
          jsonTree.textContent = treeError;
        }
        setView(view);
        metadata.textContent = record.method + ' ' + record.endpoint
          + (record.api_version ? '\\nAPI version: ' + record.api_version : '')
          + '\\n' + record.captured_at + ' | ' + record.body_bytes + ' bytes'
          + '\\nSHA-256: ' + record.sha256;
        copy.disabled = download.disabled = false;
        setStatus(treeError, !!treeError);
      } else if (message.type === 'error') {
        if (message.id && message.id !== selected) return;
        refresh.disabled = older.disabled = false;
        setStatus(message.message, true);
      } else if (message.type === 'copied' && message.id === selected) {
        setStatus('Exact payload copied.');
      }
    });
    api.postMessage({ type: 'ready' });
  </script></body></html>`;
}
