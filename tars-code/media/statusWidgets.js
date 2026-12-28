(function() {
  var taskWidget = document.getElementById('taskWidget');
  var panelSessionId = '';
  var pinnedSessionModel = '';
  var sessionEffort = '';
  var modelBackendScope = '';
  var modelKnown = false;
  var changingTo = {};

  // Keep the same session scoping on both the dashboard and chat surfaces.
  window.addEventListener('message', function(event) {
    var message = event.data || {};
    if (message.type !== 'backendContext' && message.backendScope &&
        message.backendScope !== modelBackendScope) return;
    if (message.type === 'backendContext') {
      if (message.backendScope && message.backendScope !== modelBackendScope) {
        modelBackendScope = message.backendScope;
        panelSessionId = '';
        pinnedSessionModel = '';
        sessionEffort = '';
        modelKnown = false;
        renderActiveModelWidget(null);
      }
    } else if (message.type === 'loadSession') {
      var id = message.sessionId || '';
      if (message.background === true && id !== panelSessionId) return;
      if (message.loading === true && id === panelSessionId) return;
      panelSessionId = id;
      pinnedSessionModel = message.sessionModel || '';
      sessionEffort = message.sessionEffort || '';
      // A saved conversation shown while its session loads does not say.
      modelKnown = typeof message.sessionModel === 'string' && message.loading !== true;
    } else if (message.type === 'modelUpdate' && message.sessionId === panelSessionId && typeof message.sessionModel === 'string') {
      pinnedSessionModel = message.sessionModel;
    } else if (message.type === 'modelChanging') {
      changingTo[message.sessionId] = message.name;
      if (message.sessionId === panelSessionId) renderActiveModelWidget(currentActiveModel);
    } else if (message.type === 'effortUpdate' && message.sessionId === panelSessionId) {
      sessionEffort = message.sessionEffort;
      renderActiveModelWidget(currentActiveModel);
    }
  });
  var contextWidget = document.getElementById('contextWidget');
  var usageWidget = document.getElementById('usageWidget');
  var skillWidget = document.getElementById('skillWidget');
  if (!skillWidget && contextWidget && contextWidget.parentNode) {
    skillWidget = document.createElement('div');
    skillWidget.id = 'skillWidget';
    skillWidget.hidden = true;
    skillWidget.setAttribute('aria-label', 'Loaded skills');
    if (contextWidget.nextSibling) {
      contextWidget.parentNode.insertBefore(skillWidget, contextWidget.nextSibling);
    } else {
      contextWidget.parentNode.appendChild(skillWidget);
    }
  }

  var style = document.createElement('style');
  style.textContent =
    '#skillWidget{flex-shrink:0;border-bottom:1px solid var(--border);background:transparent;font-size:11px;color:var(--text)}' +
    '.chat-main #skillWidget{display:none}' +
    '#skillWidget[hidden]{display:none}' +
    '#skillWidget .skw-header{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 10px;cursor:pointer;user-select:none;font-weight:600;letter-spacing:.02em}' +
    '#skillWidget .skw-title{display:flex;align-items:center;gap:6px;text-transform:uppercase;font-size:10px;color:var(--muted);flex-shrink:0}' +
    '#skillWidget .skw-counts{font-size:10px;color:var(--muted);font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}' +
    '#skillWidget .skw-actions{display:flex;align-items:center;gap:4px;margin-left:auto;flex-shrink:0}' +
    '#skillWidget .skw-action{border:1px solid transparent;border-radius:4px;background:var(--hover);color:var(--text);font-size:10px;line-height:1.2;padding:2px 6px;cursor:pointer}' +
    '#skillWidget .skw-action:hover{background:var(--selected)}' +
    '#skillWidget .skw-list{padding:2px 10px 8px;display:flex;flex-direction:column;gap:4px;max-height:220px;overflow-y:auto}' +
    '.sidebar-dashboard #skillWidget .skw-list{max-height:260px}' +
    '#skillWidget.collapsed .skw-list{display:none}' +
    '#skillWidget .skw-item{display:grid;grid-template-columns:14px minmax(0,1fr);gap:6px;align-items:start;line-height:1.35}' +
    '#skillWidget .skw-dot{width:8px;height:8px;border-radius:50%;margin-top:4px;background:var(--muted);opacity:.5}' +
    '#skillWidget .skw-item.active .skw-dot{background:var(--good);opacity:1}' +
    '#skillWidget .skw-name{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}' +
    '#skillWidget .skw-item.available .skw-name{color:var(--muted);font-weight:500}' +
    '#skillWidget .skw-desc{font-size:10px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}' +
    '#skillWidget .skw-chev{display:inline-block;width:10px;text-align:center;font-size:10px;color:var(--muted)}' +
    '#activeModelBar{flex-shrink:0;display:flex;align-items:center;gap:8px;padding:4px 10px 0;font-size:11px;color:var(--muted)}' +
    '#activeModelBar[hidden]{display:none!important}' +
    '#activeModelBar .model-pill{display:inline-flex;align-items:center;gap:6px;padding:2px 8px;border-radius:999px;border:1px solid var(--border);background:transparent;color:var(--text);font-family:var(--mono);font-size:11px;line-height:1.35;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer}' +
    '#activeModelBar .model-meta{opacity:.85;font-family:var(--sans);font-size:10px}' +
    '#activeModelBar .model-change{border:0;background:transparent;color:var(--accent);cursor:pointer;font-size:11px;padding:2px 4px}' +
    '#usageWidget{flex-shrink:0;border-bottom:1px solid var(--border);background:transparent;font-size:11px;color:var(--text)}' +
    '.chat-main #usageWidget{display:none}' +
    '#usageWidget[hidden]{display:none}' +
    '#usageWidget .usw-header{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:6px 10px;cursor:pointer;user-select:none;font-weight:600;letter-spacing:.02em}' +
    '#usageWidget .usw-title{display:flex;align-items:center;gap:6px;text-transform:uppercase;font-size:10px;color:var(--muted);flex-shrink:0}' +
    '#usageWidget .usw-counts{font-size:10px;color:var(--muted);font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}' +
    '#usageWidget .usw-actions{display:flex;align-items:center;gap:4px;margin-left:auto;flex-shrink:0}' +
    '#usageWidget .usw-action{border:1px solid transparent;border-radius:4px;background:var(--hover);color:var(--text);font-size:10px;line-height:1.2;padding:2px 6px;cursor:pointer}' +
    '#usageWidget .usw-action:hover{background:var(--selected)}' +
    '#usageWidget .usw-body{padding:2px 10px 8px;overflow-x:auto}' +
    '#usageWidget.collapsed .usw-body{display:none}' +
    '#usageWidget table{width:100%;border-collapse:collapse;font-size:10px;line-height:1.35}' +
    '#usageWidget th,#usageWidget td{padding:3px 6px;text-align:right;border-bottom:1px solid var(--border)}' +
    '#usageWidget th:first-child,#usageWidget td:first-child{text-align:left;font-family:var(--mono);max-width:140px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}' +
    '#usageWidget th{color:var(--muted);font-weight:600}' +
    '#usageWidget tr.total td{font-weight:600;border-top:1px solid var(--border)}' +
    '#usageWidget .usw-chev{display:inline-block;width:10px;text-align:center;font-size:10px;color:var(--muted)}';
  document.head.appendChild(style);

  var TASK_WIDGET_COLLAPSE_KEY = 'tarsTaskWidget.collapsed.v1';
  var CONTEXT_WIDGET_COLLAPSE_KEY = 'tarsContextWidget.collapsed.v1';
  var USAGE_WIDGET_COLLAPSE_KEY = 'tarsUsageWidget.collapsed.v1';
  var SKILL_WIDGET_COLLAPSE_KEY = 'tarsSkillWidget.collapsed.v1';
  var taskWidgetCollapsed = false;
  var contextWidgetCollapsed = false;
  var usageWidgetCollapsed = false;
  var skillWidgetCollapsed = false;
  try { taskWidgetCollapsed = localStorage.getItem(TASK_WIDGET_COLLAPSE_KEY) === '1'; } catch (_) { taskWidgetCollapsed = false; }
  try { contextWidgetCollapsed = localStorage.getItem(CONTEXT_WIDGET_COLLAPSE_KEY) === '1'; } catch (_) { contextWidgetCollapsed = false; }
  try { usageWidgetCollapsed = localStorage.getItem(USAGE_WIDGET_COLLAPSE_KEY) === '1'; } catch (_) { usageWidgetCollapsed = false; }
  try { skillWidgetCollapsed = localStorage.getItem(SKILL_WIDGET_COLLAPSE_KEY) === '1'; } catch (_) { skillWidgetCollapsed = false; }
  var currentTaskList = [];
  var currentContextInspector = { records: [] };
  var currentUsage = null;
  var currentSkills = { active: [], available: [] };
  var currentActiveModel = null;

  var TASK_ICONS = { pending: '\u25CB', in_progress: '\u25C9', completed: '\u2713', cancelled: '\u2717' };
  var TASK_STATUS_ORDER = { in_progress: 0, pending: 1, completed: 2, cancelled: 3 };

  function persistTaskWidgetCollapsed() {
    try { localStorage.setItem(TASK_WIDGET_COLLAPSE_KEY, taskWidgetCollapsed ? '1' : '0'); } catch (_) {}
  }

  function setTaskWidgetCollapsed(next) {
    taskWidgetCollapsed = !!next;
    if (taskWidget) {
      if (taskWidgetCollapsed) taskWidget.classList.add('collapsed');
      else taskWidget.classList.remove('collapsed');
      var chev = taskWidget.querySelector('.tw-chev');
      if (chev) chev.textContent = taskWidgetCollapsed ? '\u25B8' : '\u25BE';
    }
    persistTaskWidgetCollapsed();
  }

  function persistContextWidgetCollapsed() {
    try { localStorage.setItem(CONTEXT_WIDGET_COLLAPSE_KEY, contextWidgetCollapsed ? '1' : '0'); } catch (_) {}
  }

  function setContextWidgetCollapsed(next) {
    contextWidgetCollapsed = !!next;
    if (contextWidget) {
      if (contextWidgetCollapsed) contextWidget.classList.add('collapsed');
      else contextWidget.classList.remove('collapsed');
      var chev = contextWidget.querySelector('.ctw-chev');
      if (chev) chev.textContent = contextWidgetCollapsed ? '\u25B8' : '\u25BE';
    }
    persistContextWidgetCollapsed();
  }

  function persistSkillWidgetCollapsed() {
    try { localStorage.setItem(SKILL_WIDGET_COLLAPSE_KEY, skillWidgetCollapsed ? '1' : '0'); } catch (_) {}
  }

  function setSkillWidgetCollapsed(next) {
    skillWidgetCollapsed = !!next;
    if (skillWidget) {
      if (skillWidgetCollapsed) skillWidget.classList.add('collapsed');
      else skillWidget.classList.remove('collapsed');
      var chev = skillWidget.querySelector('.skw-chev');
      if (chev) chev.textContent = skillWidgetCollapsed ? '\u25B8' : '\u25BE';
    }
    persistSkillWidgetCollapsed();
  }

  function persistUsageWidgetCollapsed() {
    try { localStorage.setItem(USAGE_WIDGET_COLLAPSE_KEY, usageWidgetCollapsed ? '1' : '0'); } catch (_) {}
  }

  function setUsageWidgetCollapsed(next) {
    usageWidgetCollapsed = !!next;
    if (usageWidget) {
      if (usageWidgetCollapsed) usageWidget.classList.add('collapsed');
      else usageWidget.classList.remove('collapsed');
      var chev = usageWidget.querySelector('.usw-chev');
      if (chev) chev.textContent = usageWidgetCollapsed ? '\u25B8' : '\u25BE';
    }
    persistUsageWidgetCollapsed();
  }

  function renderUsageWidget(payload) {
    currentUsage = payload;
    if (window.TARS_USAGE_WIDGET) window.TARS_USAGE_WIDGET.render(payload);
  }

  function hasUsage(payload) {
    return window.TARS_USAGE_WIDGET ? window.TARS_USAGE_WIDGET.hasUsage(payload) : false;
  }

  function setUsageSession(sessionId) {
    if (window.TARS_USAGE_WIDGET) window.TARS_USAGE_WIDGET.setSession(sessionId);
  }


  function numberValue(value) {
    var n = Number(value);
    return Number.isFinite(n) ? n : 0;
  }

  function compactNumber(value) {
    var n = numberValue(value);
    if (n >= 1000000) return (n / 1000000).toFixed(1).replace(/\.0$/, '') + 'M';
    if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return String(n);
  }

  function contextRecords(payload) {
    var records = payload && Array.isArray(payload.records) ? payload.records : [];
    return records.filter(function(r) { return r && typeof r === 'object'; });
  }

  function hasContextRecords(payload) {
    return contextRecords(payload).length > 0;
  }

  function contextBucketLabel(name) {
    var labels = {
      instructions: 'Instructions',
      session_summary: 'Session summary',
      chat_user: 'User chat',
      chat_assistant: 'Assistant chat',
      prior_turn_tools: 'Prior tool facts',
      timeout_evidence: 'Timeout evidence',
      dedup_pointer: 'Dedup pointer',
      action_ledger: 'Action ledger',
      tool_replay: 'Tool replay',
      unknown: 'Unknown'
    };
    return labels[name] || name;
  }

  function renderContextWidget(payload) {
    if (!contextWidget) return;
    currentContextInspector = payload && typeof payload === 'object' ? payload : { records: [] };
    var records = contextRecords(currentContextInspector);
    if (!records.length) {
      contextWidget.hidden = true;
      contextWidget.innerHTML = '';
      return;
    }
    // Token and cache figures arrive when a request ends. Until then, show the last finished one.
    var finished = records.filter(function(record) { return record.input_tokens != null; });
    var latest = finished[finished.length - 1] || records[records.length - 1];
    contextWidget.hidden = false;
    if (contextWidgetCollapsed) contextWidget.classList.add('collapsed');
    else contextWidget.classList.remove('collapsed');
    contextWidget.innerHTML = '';

    var inputTokens = numberValue(latest.input_tokens);
    var approxTokens = numberValue(latest.approx_input_tokens);
    var cachePct = latest.cache_hit_pct == null ? null : numberValue(latest.cache_hit_pct);
    var tokenLabel = inputTokens ? compactNumber(inputTokens) + ' in' : '~' + compactNumber(approxTokens) + ' tok';
    var cacheLabel = cachePct == null ? '' : ' \u00b7 cache ' + cachePct + '%';
    var header = document.createElement('div');
    header.className = 'ctw-header';
    header.setAttribute('role', 'button');
    header.setAttribute('aria-expanded', contextWidgetCollapsed ? 'false' : 'true');
    var title = document.createElement('span');
    title.className = 'ctw-title';
    title.innerHTML = '<span class="ctw-chev">' + (contextWidgetCollapsed ? '\u25B8' : '\u25BE') + '</span> Context';
    var counts = document.createElement('span');
    counts.className = 'ctw-counts';
    var headerModel = latest.model ? String(latest.model).split('/').pop() : '';
    counts.textContent = 'iter ' + (latest.iteration == null ? '?' : latest.iteration) + ' \u00b7 ' + tokenLabel + cacheLabel + (headerModel ? (' \u00b7 ' + headerModel) : '');
    header.appendChild(title);
    header.appendChild(counts);
    contextWidget.appendChild(header);

    var body = document.createElement('div');
    body.className = 'ctw-list';
    var stats = document.createElement('div');
    stats.className = 'ctw-stats';
    var cached = numberValue(latest.cached_input_tokens);
    var output = numberValue(latest.output_tokens);
    var chars = numberValue(latest.total_chars);
    stats.textContent = compactNumber(chars) + ' chars';
    if (inputTokens) stats.textContent += ' \u00b7 ' + compactNumber(cached) + ' cached \u00b7 ' + compactNumber(output) + ' out';
    if (latest.model) stats.textContent += ' \u00b7 ' + latest.model;
    body.appendChild(stats);

    var buckets = latest.buckets && typeof latest.buckets === 'object' ? latest.buckets : {};
    var rows = Object.keys(buckets).map(function(k) {
      return { key: k, value: numberValue(buckets[k]) };
    }).filter(function(row) { return row.value > 0; }).sort(function(a, b) { return b.value - a.value; }).slice(0, 8);
    var maxBucket = rows.length ? rows[0].value : 1;
    for (var i = 0; i < rows.length; i++) {
      var row = document.createElement('div');
      row.className = 'ctw-row';
      var label = document.createElement('span');
      label.className = 'ctw-label';
      label.textContent = contextBucketLabel(rows[i].key);
      var bar = document.createElement('span');
      bar.className = 'ctw-bar';
      var fill = document.createElement('span');
      fill.className = 'ctw-fill';
      fill.style.width = Math.max(4, Math.round(rows[i].value * 100 / maxBucket)) + '%';
      bar.appendChild(fill);
      var value = document.createElement('span');
      value.className = 'ctw-value';
      value.textContent = compactNumber(rows[i].value);
      row.appendChild(label);
      row.appendChild(bar);
      row.appendChild(value);
      body.appendChild(row);
    }
    contextWidget.appendChild(body);
    header.addEventListener('click', function() { setContextWidgetCollapsed(!contextWidgetCollapsed); });
  }

  function sortTasksForDisplay(tasks) {
    return tasks.slice().sort(function(a, b) {
      var sa = TASK_STATUS_ORDER[a.status] != null ? TASK_STATUS_ORDER[a.status] : 99;
      var sb = TASK_STATUS_ORDER[b.status] != null ? TASK_STATUS_ORDER[b.status] : 99;
      if (sa !== sb) return sa - sb;
      return 0;
    });
  }

  function renderTaskWidget(tasks) {
    if (!taskWidget) return;
    currentTaskList = Array.isArray(tasks) ? tasks : [];
    if (!currentTaskList.length) {
      taskWidget.hidden = true;
      taskWidget.innerHTML = '';
      return;
    }
    taskWidget.hidden = false;
    if (taskWidgetCollapsed) taskWidget.classList.add('collapsed');
    else taskWidget.classList.remove('collapsed');

    var counts = { pending: 0, in_progress: 0, completed: 0, cancelled: 0 };
    for (var i = 0; i < currentTaskList.length; i++) {
      var s = currentTaskList[i].status || 'pending';
      if (counts[s] != null) counts[s]++;
    }
    var total = currentTaskList.length;
    var done = counts.completed + counts.cancelled;
    var summary = done + '/' + total;
    if (counts.in_progress) summary += ' \u00b7 ' + counts.in_progress + ' in progress';
    if (counts.pending) summary += ' \u00b7 ' + counts.pending + ' pending';

    var headerHtml =
      '<div class="tw-header" role="button" aria-expanded="' + (taskWidgetCollapsed ? 'false' : 'true') + '">' +
        '<span class="tw-title"><span class="tw-chev">' + (taskWidgetCollapsed ? '\u25B8' : '\u25BE') + '</span> Tasks</span>' +
        '<span class="tw-counts">' + summary + '</span>' +
      '</div>';

    taskWidget.innerHTML = headerHtml;
    var list = document.createElement('div');
    list.className = 'tw-list';
    var sorted = sortTasksForDisplay(currentTaskList);
    for (var j = 0; j < sorted.length; j++) {
      var t = sorted[j];
      var status = String(t.status || 'pending');
      var item = document.createElement('div');
      item.className = 'tw-item ' + status;
      var iconEl = document.createElement('span');
      iconEl.className = 'tw-icon';
      iconEl.textContent = Object.prototype.hasOwnProperty.call(TASK_ICONS, status) ? TASK_ICONS[status] : '?';
      var desc = document.createElement('span');
      desc.className = 'tw-desc';
      desc.textContent = String(t.description == null ? t.id : t.description);
      item.appendChild(iconEl);
      item.appendChild(desc);
      list.appendChild(item);
    }
    taskWidget.appendChild(list);
    var hdr = taskWidget.querySelector('.tw-header');
    if (hdr) {
      hdr.addEventListener('click', function() { setTaskWidgetCollapsed(!taskWidgetCollapsed); });
    }
  }

  function skillItems(payload) {
    var active = payload && Array.isArray(payload.active) ? payload.active : [];
    var available = payload && Array.isArray(payload.available) ? payload.available : [];
    var seen = {};
    var out = [];
    for (var i = 0; i < active.length; i++) {
      if (!active[i] || !active[i].name) continue;
      seen[active[i].name] = true;
      out.push(Object.assign({}, active[i], { active: true }));
    }
    for (var j = 0; j < available.length; j++) {
      if (!available[j] || !available[j].name || seen[available[j].name]) continue;
      out.push(Object.assign({}, available[j], { active: available[j].active === true }));
    }
    return out;
  }

  function hasSkills(payload) {
    return skillItems(payload).length > 0;
  }

  function requestSkillImprovementReview(event) {
    if (event) {
      event.preventDefault();
      event.stopPropagation();
    }
    window.dispatchEvent(new CustomEvent('tarsSkillImprovementReviewRequested', {
      detail: { turnId: currentSkills && currentSkills.turn_id != null ? currentSkills.turn_id : null }
    }));
  }

  function renderSkillsWidget(payload) {
    if (!skillWidget) return;
    currentSkills = payload && typeof payload === 'object' ? payload : { active: [], available: [] };
    var items = skillItems(currentSkills);
    if (!items.length) {
      skillWidget.hidden = true;
      skillWidget.innerHTML = '';
      return;
    }
    skillWidget.hidden = false;
    if (skillWidgetCollapsed) skillWidget.classList.add('collapsed');
    else skillWidget.classList.remove('collapsed');
    skillWidget.innerHTML = '';

    var activeCount = 0;
    for (var i = 0; i < items.length; i++) {
      if (items[i].active) activeCount++;
    }
    var summary = activeCount + ' active \u00b7 ' + items.length + ' available';
    if (currentSkills.turn_id != null) summary += ' \u00b7 turn ' + currentSkills.turn_id;

    var header = document.createElement('div');
    header.className = 'skw-header';
    header.setAttribute('role', 'button');
    header.setAttribute('aria-expanded', skillWidgetCollapsed ? 'false' : 'true');
    var title = document.createElement('span');
    title.className = 'skw-title';
    title.innerHTML = '<span class="skw-chev">' + (skillWidgetCollapsed ? '\u25B8' : '\u25BE') + '</span> Skills';
    var counts = document.createElement('span');
    counts.className = 'skw-counts';
    counts.textContent = summary;
    var actions = document.createElement('span');
    actions.className = 'skw-actions';
    var improveButton = document.createElement('button');
    improveButton.type = 'button';
    improveButton.className = 'skw-action';
    improveButton.textContent = 'Improve';
    improveButton.title = 'Analyze recent turns and propose project skill updates';
    improveButton.addEventListener('click', requestSkillImprovementReview);
    actions.appendChild(improveButton);
    header.appendChild(title);
    header.appendChild(counts);
    header.appendChild(actions);
    skillWidget.appendChild(header);

    var body = document.createElement('div');
    body.className = 'skw-list';
    for (var j = 0; j < items.length; j++) {
      var item = document.createElement('div');
      item.className = 'skw-item ' + (items[j].active ? 'active' : 'available');
      var dot = document.createElement('span');
      dot.className = 'skw-dot';
      var text = document.createElement('div');
      var name = document.createElement('div');
      name.className = 'skw-name';
      name.textContent = String(items[j].name);
      var desc = document.createElement('div');
      desc.className = 'skw-desc';
      desc.textContent = items[j].active ? (items[j].description || 'Loaded this turn') : (items[j].description || 'Available');
      if (items[j].path) {
        item.title = String(items[j].path);
      }
      text.appendChild(name);
      text.appendChild(desc);
      item.appendChild(dot);
      item.appendChild(text);
      body.appendChild(item);
    }
    skillWidget.appendChild(body);
    header.addEventListener('click', function() { setSkillWidgetCollapsed(!skillWidgetCollapsed); });
  }

  function renderActiveModelWidget(payload) {
    currentActiveModel = payload && payload.model ? payload :
      (pinnedSessionModel ? { model: pinnedSessionModel } : null);
    var bar = document.getElementById('activeModelBar');
    if (!bar) {
      var host = document.getElementById('bar');
      if (!host) return;
      bar = document.createElement('div');
      bar.id = 'activeModelBar';
      bar.setAttribute('aria-label', 'Active model');
      host.insertBefore(bar, host.firstChild);
    }
    if (!currentActiveModel && modelKnown) currentActiveModel = { model: '', display_name: 'Default model' };
    if (!currentActiveModel) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    bar.hidden = false;
    var name = currentActiveModel.display_name || String(currentActiveModel.model).split('/').pop();
    var meta = [];
    if (currentActiveModel.tier) meta.push(currentActiveModel.tier);
    if (currentActiveModel.iteration) meta.push('iter ' + currentActiveModel.iteration);
    bar.innerHTML = '';
    var pill = document.createElement('button');
    pill.type = 'button';
    pill.className = 'model-pill';
    pill.title = 'Change active model' + (currentActiveModel.model ? ' (' + currentActiveModel.model + ')' : '');
    var nextName = changingTo[panelSessionId];
    pill.textContent = nextName ? 'Changing to ' + nextName + '\u2026' : name;
    pill.disabled = !!nextName || !panelSessionId || !window.TARS_WEBVIEW_API;
    pill.addEventListener('click', function() {
      window.TARS_WEBVIEW_API.postMessage({ type: 'changeSessionModel', sessionId: panelSessionId, currentModel: pinnedSessionModel || currentActiveModel.model });
    });
    bar.appendChild(pill);
    if (sessionEffort && pinnedSessionModel) {
      var effort = document.createElement('button');
      effort.type = 'button';
      effort.className = 'model-pill';
      effort.title = 'Reasoning effort';
      effort.textContent = sessionEffort === 'xhigh' ? 'Extra high' : sessionEffort[0].toUpperCase() + sessionEffort.slice(1);
      effort.disabled = pill.disabled;
      effort.addEventListener('click', function() {
        window.TARS_WEBVIEW_API.postMessage({ type: 'changeSessionEffort', sessionId: panelSessionId, model: pinnedSessionModel, currentEffort: sessionEffort });
      });
      bar.appendChild(effort);
    }
    if (meta.length) {
      var details = document.createElement('span');
      details.className = 'model-meta';
      details.textContent = meta.join(' \u00b7 ');
      bar.appendChild(details);
    }
    var change = document.createElement('button');
    change.type = 'button';
    change.className = 'model-change';
    change.textContent = 'Change model';
    change.disabled = pill.disabled;
    change.title = change.disabled ? 'Waiting for the session to load' :
      'Keep this chat and continue it with another model';
    change.addEventListener('click', function() { pill.click(); });
    bar.appendChild(change);
    if (currentActiveModel.rationale) {
      bar.title = String(currentActiveModel.rationale);
    }
  }

  function renderSessionSideWidgets(nextTasks, nextContext, nextSkills, preserveExisting, nextUsage) {
    var hasNextTasks = Array.isArray(nextTasks) && nextTasks.length > 0;
    var hasExistingTasks = Array.isArray(currentTaskList) && currentTaskList.length > 0;
    if (hasNextTasks || !preserveExisting || !hasExistingTasks) {
      renderTaskWidget(nextTasks || []);
    }

    var hasNextContext = hasContextRecords(nextContext);
    var hasExistingContext = hasContextRecords(currentContextInspector);
    if (hasNextContext || !preserveExisting || !hasExistingContext) {
      renderContextWidget(nextContext || { records: [] });
    }

    var hasNextUsage = hasUsage(nextUsage);
    var hasExistingUsage = hasUsage(currentUsage);
    if (hasNextUsage || !preserveExisting || !hasExistingUsage) {
      renderUsageWidget(nextUsage || null);
    }

    var hasNextSkills = hasSkills(nextSkills);
    var hasExistingSkills = hasSkills(currentSkills);
    if (hasNextSkills || !preserveExisting || !hasExistingSkills) {
      renderSkillsWidget(nextSkills || { active: [], available: [] });
    }
  }

  function captureSessionState() {
    return {
      sessionModel: pinnedSessionModel,
      sessionEffort: sessionEffort,
      activeModel: currentActiveModel,
      tasks: currentTaskList,
      context: currentContextInspector,
      skills: currentSkills,
      usage: currentUsage
    };
  }

  function restoreSessionState(sessionId, snapshot) {
    panelSessionId = sessionId;
    pinnedSessionModel = snapshot.sessionModel;
    sessionEffort = snapshot.sessionEffort || '';
    renderSessionSideWidgets(snapshot.tasks, snapshot.context, snapshot.skills, false, snapshot.usage);
    renderActiveModelWidget(snapshot.activeModel);
  }

  window.TARS_STATUS_WIDGETS = {
    renderContextWidget: renderContextWidget,
    renderTaskWidget: renderTaskWidget,
    renderSkillsWidget: renderSkillsWidget,
    renderUsageWidget: renderUsageWidget,
    setUsageSession: setUsageSession,
    renderActiveModelWidget: renderActiveModelWidget,
    renderSessionSideWidgets: renderSessionSideWidgets,
    captureSessionState: captureSessionState,
    restoreSessionState: restoreSessionState
  };
})();
