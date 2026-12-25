(function() {
  var widget = document.getElementById('objectiveTreeWidget');
  if (!widget) return;

  var sessionId = '';
  var tree = null;
  var expanded = true;
  var collapsedNodes = new Set();
  var labels = {
    active: 'Active', in_progress: 'Active', pending: 'Pending', blocked: 'Blocked',
    completed: 'Done', cancelled: 'Cancelled'
  };

  var style = document.createElement('style');
  style.textContent =
    '#objectiveTreeWidget{flex-shrink:0;border-top:1px solid var(--vscode-panel-border);background:var(--vscode-sideBar-background);font-size:11px}' +
    '#objectiveTreeWidget[hidden]{display:none}' +
    '#objectiveTreeWidget>details>summary{cursor:pointer;padding:7px 10px;background:var(--vscode-sideBarSectionHeader-background,rgba(255,255,255,.03));font-size:10px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;list-style-position:inside}' +
    '#objectiveTreeWidget>details>summary:hover,.ot-node>details>summary:hover{background:var(--vscode-list-hoverBackground,rgba(128,128,128,.12))}' +
    '#objectiveTreeWidget .ot-count{float:right;color:var(--vscode-descriptionForeground);font-weight:400;letter-spacing:normal;text-transform:none}' +
    '#objectiveTreeWidget .ot-body{max-height:38vh;overflow-y:auto;padding:5px 8px 9px}' +
    '#objectiveTreeWidget .ot-empty{padding:5px;color:var(--vscode-descriptionForeground)}' +
    '#objectiveTreeWidget ul{list-style:none;margin:0;padding:0 0 0 12px;border-left:1px solid var(--vscode-widget-border,rgba(128,128,128,.28))}' +
    '#objectiveTreeWidget .ot-body>ul{padding-left:0;border-left:0}' +
    '#objectiveTreeWidget .ot-node{min-width:0}' +
    '#objectiveTreeWidget .ot-node>details>summary{display:flex;align-items:flex-start;cursor:pointer;border-radius:3px}' +
    '#objectiveTreeWidget .ot-node>details>summary::before{content:"\\25B8";flex:none;padding:4px 0}' +
    '#objectiveTreeWidget .ot-node>details[open]>summary::before{content:"\\25BE"}' +
    '#objectiveTreeWidget .ot-node>details>summary>.ot-row{flex:1}' +
    '#objectiveTreeWidget .ot-row{display:flex;gap:6px;align-items:flex-start;padding:4px 3px;border-radius:3px;min-width:0}' +
    '#objectiveTreeWidget .ot-current{background:var(--vscode-list-activeSelectionBackground,rgba(55,148,255,.18));color:var(--vscode-list-activeSelectionForeground,var(--vscode-foreground))}' +
    '#objectiveTreeWidget .ot-label{flex:1;min-width:0;overflow-wrap:anywhere;line-height:1.4}' +
    '#objectiveTreeWidget .ot-reason{display:block;color:var(--vscode-descriptionForeground);font-size:10px}' +
    '#objectiveTreeWidget .ot-status{flex-shrink:0;color:var(--vscode-descriptionForeground);font-size:10px;white-space:nowrap}' +
    '#objectiveTreeWidget .ot-current .ot-status{color:inherit}' +
    '#objectiveTreeWidget .ot-blocked .ot-status{color:var(--vscode-errorForeground,#f14c4c)}' +
    '#objectiveTreeWidget .ot-completed .ot-status{color:var(--vscode-testing-iconPassed,#73c991)}';
  document.head.appendChild(style);

  function nodeRow(node) {
    var row = document.createElement('div');
    row.className = 'ot-row ot-' + String(node.status || 'pending').replace(/[^a-z_]/g, '');
    if (tree.active_node_id === node.id) {
      row.classList.add('ot-current');
      row.setAttribute('aria-current', 'step');
    }
    var title = document.createElement('span');
    title.className = 'ot-label';
    title.textContent = node.description || node.id;
    title.title = title.textContent;
    if (node.status === 'blocked' && node.blocked_reason) {
      var reason = document.createElement('span');
      reason.className = 'ot-reason';
      reason.textContent = (Number.isInteger(node.blocked_at_turn) ?
        'Turn ' + node.blocked_at_turn + ': ' : '') + node.blocked_reason;
      title.appendChild(reason);
    }
    row.appendChild(title);
    var status = document.createElement('span');
    status.className = 'ot-status';
    status.textContent = labels[node.status] || node.status || 'Pending';
    row.appendChild(status);
    return row;
  }

  function renderNode(node, children, seen) {
    if (seen.has(node.id)) return null;
    seen.add(node.id);
    var item = document.createElement('li');
    item.className = 'ot-node';
    var descendants = children.get(node.id) || [];
    if (!descendants.length) {
      item.appendChild(nodeRow(node));
      return item;
    }
    var branch = document.createElement('details');
    branch.open = !collapsedNodes.has(node.id);
    branch.addEventListener('toggle', function() {
      if (!branch.isConnected) return;
      if (branch.open) collapsedNodes.delete(node.id);
      else collapsedNodes.add(node.id);
    });
    var header = document.createElement('summary');
    header.appendChild(nodeRow(node));
    branch.appendChild(header);
    var list = document.createElement('ul');
    descendants.forEach(function(child) {
      var element = renderNode(child, children, seen);
      if (element) list.appendChild(element);
    });
    branch.appendChild(list);
    item.appendChild(branch);
    return item;
  }

  function render() {
    var nodes = tree && Array.isArray(tree.nodes) ? tree.nodes.filter(function(node) {
      return node && (node.id === tree.root_id || node.status !== 'superseded');
    }) : [];
    var visibleIds = new Set(nodes.map(function(node) { return node.id; }));
    widget.hidden = !sessionId;
    widget.replaceChildren();
    if (!sessionId) return;
    var container = document.createElement('details');
    container.open = expanded;
    container.addEventListener('toggle', function() {
      if (container.isConnected) expanded = container.open;
    });
    var heading = document.createElement('summary');
    heading.appendChild(document.createTextNode('Objective tree'));
    if (nodes.length) {
      var count = document.createElement('span');
      count.className = 'ot-count';
      var steps = Math.max(0, nodes.length - 1);
      count.textContent = steps + (steps === 1 ? ' step' : ' steps');
      heading.appendChild(count);
    }
    container.appendChild(heading);
    var body = document.createElement('div');
    body.className = 'ot-body';
    if (!nodes.length) {
      var empty = document.createElement('div');
      empty.className = 'ot-empty';
      empty.textContent = 'No objective tree for this session';
      body.appendChild(empty);
    } else {
      var children = new Map();
      nodes.forEach(function(node) {
        if (!node || typeof node.id !== 'string') return;
        var parent = visibleIds.has(node.parent_id) ? node.parent_id :
          (node.id === tree.root_id ? '' : tree.root_id);
        if (!children.has(parent)) children.set(parent, []);
        children.get(parent).push(node);
      });
      var roots = nodes.filter(function(node) {
        return node && (node.id === tree.root_id || !node.parent_id);
      });
      var list = document.createElement('ul');
      var seen = new Set();
      roots.forEach(function(node) {
        var element = renderNode(node, children, seen);
        if (element) list.appendChild(element);
      });
      body.appendChild(list);
    }
    container.appendChild(body);
    widget.appendChild(container);
  }

  window.addEventListener('message', function(event) {
    var message = event.data || {};
    if (message.type === 'loadSession') {
      var id = message.sessionId || '';
      if (message.background === true && id !== sessionId) return;
      if (message.loading === true && id === sessionId) return;
      var nextTree = message.objectiveTree || null;
      if (id === sessionId && nextTree && tree && nextTree.revision < tree.revision) return;
      if (id !== sessionId) {
        collapsedNodes.clear();
        expanded = true;
      }
      sessionId = id;
      tree = nextTree;
      render();
    } else if (message.type === 'taskUpdate' && message.sessionId === sessionId && sessionId) {
      var next = message.objectiveTree;
      if (next && tree && next.revision < tree.revision) return;
      tree = next || null;
      render();
    }
  });
})();
