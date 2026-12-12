(function() {
  var widget = document.getElementById('usageWidget');
  var collapsed = false;
  var current = null;
  var baseline = null;
  var sessionId = '';

  function numberValue(value) { var n = Number(value); return Number.isFinite(n) ? n : 0; }
  function compactNumber(value) {
    var n = numberValue(value);
    if (n >= 1000000) return (n / 1000000).toFixed(1).replace(/\.0$/, '') + 'M';
    if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return String(n);
  }
  function formatCost(value) {
    if (value == null || value === '') return '\u2014';
    var n = Number(value);
    if (!Number.isFinite(n)) return '\u2014';
    return '~$' + (n < 0.01 ? n.toFixed(4) : n.toFixed(2));
  }
  function clone(value) {
    try { return value && JSON.parse(JSON.stringify(value)); } catch (_) { return null; }
  }
  function delta(payload) {
    if (!baseline) return payload;
    var result = clone(payload) || {}, models = {}, currentModels = payload.by_model || {}, oldModels = baseline.by_model || {};
    Object.keys(currentModels).forEach(function(model) {
      var now = currentModels[model] || {}, old = oldModels[model] || {}, rec = {};
      ['calls', 'input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_tokens'].forEach(function(key) {
        rec[key] = Math.max(0, numberValue(now[key]) - numberValue(old[key]));
      });
      rec.estimated_cost_usd = now.estimated_cost_usd == null || old.estimated_cost_usd == null ? now.estimated_cost_usd : Math.max(0, numberValue(now.estimated_cost_usd) - numberValue(old.estimated_cost_usd));
      models[model] = rec;
    });
    result.by_model = models;
    result.totals = Object.assign({}, payload.totals || {});
    var nowTotals = payload.totals || {}, oldTotals = baseline.totals || {};
    ['calls', 'input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_tokens', 'total_tokens'].forEach(function(key) {
      result.totals[key] = Math.max(0, numberValue(nowTotals[key]) - numberValue(oldTotals[key]));
    });
    result.totals.estimated_cost_usd = nowTotals.estimated_cost_usd == null || oldTotals.estimated_cost_usd == null ? nowTotals.estimated_cost_usd : Math.max(0, numberValue(nowTotals.estimated_cost_usd) - numberValue(oldTotals.estimated_cost_usd));
    return result;
  }
  function rows(payload) {
    var models = payload && payload.by_model && typeof payload.by_model === 'object' ? payload.by_model : {};
    return Object.keys(models).map(function(model) {
      var rec = models[model] || {};
      return { model: model, calls: numberValue(rec.calls), input_tokens: numberValue(rec.input_tokens), output_tokens: numberValue(rec.output_tokens), total_tokens: numberValue(rec.input_tokens) + numberValue(rec.output_tokens), estimated_cost_usd: rec.estimated_cost_usd };
    }).sort(function(a, b) { return b.output_tokens - a.output_tokens || b.calls - a.calls; });
  }
  function render(payload) {
    if (!widget) return;
    current = payload && typeof payload === 'object' ? payload : null;
    var display = delta(current), list = rows(display);
    if (!list.length) { widget.hidden = true; widget.innerHTML = ''; return; }
    widget.hidden = false; widget.classList.toggle('collapsed', collapsed); widget.innerHTML = '';
    var totals = display.totals || {}, totalTokens = numberValue(totals.total_tokens), totalCalls = numberValue(totals.calls);
    var header = document.createElement('div'); header.className = 'usw-header'; header.setAttribute('role', 'button');
    var title = document.createElement('span'); title.className = 'usw-title'; title.innerHTML = '<span class="usw-chev">' + (collapsed ? '\u25B8' : '\u25BE') + '</span> Models';
    var counts = document.createElement('span'); counts.className = 'usw-counts'; counts.textContent = list.length + ' model' + (list.length === 1 ? '' : 's') + ' \u00b7 ' + compactNumber(totalTokens) + ' tok \u00b7 ' + totalCalls + ' calls';
    var actions = document.createElement('span'); actions.className = 'usw-actions';
    var reset = document.createElement('button'); reset.type = 'button'; reset.className = 'usw-action'; reset.textContent = 'Reset'; reset.title = 'Reset cost totals and measure from now on';
    reset.addEventListener('click', function(event) { event.preventDefault(); event.stopPropagation(); baseline = clone(current); render(current); });
    actions.appendChild(reset); header.appendChild(title); header.appendChild(counts); header.appendChild(actions); widget.appendChild(header);
    var table = document.createElement('table'); table.innerHTML = '<thead><tr><th>Model</th><th>Calls</th><th>In</th><th>Out</th><th>Total</th><th>Cost</th></tr></thead>';
    var body = document.createElement('tbody');
    list.forEach(function(row) {
      var tr = document.createElement('tr');
      var model = document.createElement('td'); model.title = String(row.model); model.textContent = String(row.model).split('/').pop(); tr.appendChild(model);
      [compactNumber(row.calls), compactNumber(row.input_tokens), compactNumber(row.output_tokens), compactNumber(row.total_tokens), formatCost(row.estimated_cost_usd)]
        .forEach(function(value) { var td = document.createElement('td'); td.textContent = value; tr.appendChild(td); });
      body.appendChild(tr);
    });
    var total = document.createElement('tr'); total.className = 'total'; total.innerHTML = '<td>Total</td><td>' + compactNumber(totalCalls) + '</td><td>' + compactNumber(totals.input_tokens) + '</td><td>' + compactNumber(totals.output_tokens) + '</td><td>' + compactNumber(totalTokens) + '</td><td>' + formatCost(totals.estimated_cost_usd) + '</td>'; body.appendChild(total); table.appendChild(body);
    var content = document.createElement('div'); content.className = 'usw-body'; content.appendChild(table); widget.appendChild(content);
    header.addEventListener('click', function() { collapsed = !collapsed; render(current); });
  }
  window.TARS_USAGE_WIDGET = {
    hasUsage: function(payload) { return rows(payload).length > 0; },
    render: render,
    setSession: function(id) { id = String(id || ''); if (id !== sessionId) { sessionId = id; current = null; baseline = null; } }
  };
})();
