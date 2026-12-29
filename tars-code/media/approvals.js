(function() {
  // The server previews the frozen batch as { working_directory, outside_project: { paths, folders }, operations: [{ tool, arguments }] }.
  function showOperations(message, control, submit) {
    var code = message.querySelector('pre code');
    var preview;
    try { preview = JSON.parse(code.textContent); } catch (error) { return; }
    if (!preview || !Array.isArray(preview.operations) || !preview.operations.length) return;
    var outside = preview.outside_project;
    if (outside) {
      control.querySelector('.tool-approval-label').textContent = 'Allow TARS to change files outside this project?';
      if (outside.folders.length) addAlways(control, outside.folders, submit);
    }
    var list = document.createElement('div'); list.className = 'approval-operations';
    function add(name, value) {
      var row = document.createElement('div'); row.className = 'approval-argument';
      var key = document.createElement('span'); key.textContent = name;
      var text = document.createElement('code'); text.textContent = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
      row.appendChild(key); row.appendChild(text); list.appendChild(row);
    }
    if (outside) add('outside', outside.paths.join('\n'));
    preview.operations.forEach(function(operation) {
      var tool = document.createElement('div'); tool.className = 'approval-tool'; tool.textContent = operation.tool;
      list.appendChild(tool);
      Object.keys(operation.arguments || {}).forEach(function(name) {
        if (['approval_required', 'changes_outside_project', 'timeout_class'].indexOf(name) < 0) add(name, operation.arguments[name]);
      });
    });
    add('in', preview.working_directory);
    Array.prototype.forEach.call(message.childNodes, function(node) {
      if (node.nodeType === 1 && node !== control && (node.tagName === 'P' || node.contains(code))) node.style.display = 'none';
    });
    control.insertBefore(list, control.children[1]);
  }
  function addAlways(control, folders, submit) {
    var always = document.createElement('button'); always.className = 'tool-approval-btn secondary'; always.type = 'button';
    always.textContent = folders.length === 1 ? 'Always allow in ' + folders[0].split(/[\\/]/).pop() : 'Always allow in these ' + folders.length + ' folders';
    always.title = 'TARS will not ask again before it changes files in:\n' + folders.join('\n') + '\nYou can undo this in Settings.';
    always.addEventListener('click', function() { submit('always'); });
    control.insertBefore(always, control.lastElementChild);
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
      control.querySelectorAll('button').forEach(function(button) { button.disabled = true; });
      window.sendMessage('', [], true, { kind: kind, decision: decision, target: turnUid });
    }
    approve.addEventListener('click', function() { submit('approve'); });
    cancel.addEventListener('click', function() { submit('reject'); });
    control.appendChild(label); control.appendChild(approve); control.appendChild(cancel); message.appendChild(control);
    if (kind === 'tool') showOperations(message, control, submit);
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
