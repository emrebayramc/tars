(function() {
  function turnIsActive() {
    var send = document.getElementById('send');
    if (!send) return false;
    var label = (send.textContent || '').trim();
    return send.classList.contains('stop') || label === 'Stop' || label === 'Stopping...';
  }

  function updateButtonState(button) {
    var disabled = turnIsActive();
    if (button.disabled !== disabled) button.disabled = disabled;
    var action = button.dataset.action || '';
    button.title = action || 'Reply to TARS';
    button.setAttribute('aria-label', action ? button.dataset.label + ': ' + action : 'Reply to TARS');
  }

  function updateAllButtonStates() {
    var buttons = document.querySelectorAll('.next-action-button');
    for (var i = 0; i < buttons.length; i++) {
      updateButtonState(buttons[i]);
    }
  }

  // Offers come only from the typed fields the backend sends with a message
  // (`next_action`, `selected_work`); the answer text is never parsed.
  function addNextActionControl(message) {
    if (!message || message.dataset.nextActionReady === 'true') return;
    if (message.classList.contains('streaming')) return;
    var typedAction = message.tarsNextAction;
    if (typedAction && typedAction.kind === 'wait') {
      message.dataset.nextActionReady = 'true';
      return;
    }
    var inputAction = typedAction && typedAction.kind === 'input';
    var selectedWork = !typedAction && message.tarsSelectedWork;
    if (selectedWork && !message.dataset.turnUid) return;
    var action = typedAction && (typedAction.kind === 'execute' || inputAction)
      ? typedAction.text
      : selectedWork ? selectedWork.text : '';
    if (!action) return;

    message.dataset.nextActionReady = 'true';
    var control = document.createElement('div');
    control.className = 'next-action-control';
    if (selectedWork) control.dataset.selectedWork = 'true';
    var labels = {
      continuation: 'Run as continuation',
      correction: 'Run as correction',
      new_goal: 'Run as new task',
      input: 'Reply',
      selected_work: 'Continue selected work',
      untyped: 'Go with next action'
    };
    var offeredScope = message.tarsNextAction && message.tarsNextAction.scope;
    var scopes = selectedWork ? ['selected_work'] : inputAction ? ['input'] :
      offeredScope && labels[offeredScope] ? [offeredScope] :
      ['continuation', 'correction', 'new_goal'];
    if (!message.dataset.turnUid && !inputAction) scopes = ['untyped'];
    var actionButtons = [];
    scopes.forEach(function(scope) {
      var button = document.createElement('button');
      button.className = 'next-action-button';
      button.type = 'button';
      button.textContent = labels[scope];
      button.dataset.label = labels[scope];
      button.dataset.action = action;
      button.addEventListener('click', function() {
        if (button.disabled) return;
        if (scope === 'input') {
          var composer = document.getElementById('input');
          if (composer && typeof composer.focus === 'function') composer.focus();
          return;
        }
        if (typeof window.sendMessage !== 'function') return;
        actionButtons.forEach(function(item) { item.disabled = true; });
        var selected = message.dataset.turnUid
          ? JSON.stringify({ turn_uid: message.dataset.turnUid,
              scope: scope === 'selected_work' ? 'continuation' : scope }) : '';
        window.sendMessage(action, [], false, null, [], '', '', selected);
      });
      actionButtons.push(button);
      control.appendChild(button);
      updateButtonState(button);
    });
    message.appendChild(control);
  }

  function renderNextActionControls() {
    var messages = document.querySelectorAll('.msg.assistant:not(.thinking):not(.streaming)');
    for (var i = 0; i < messages.length; i++) {
      if (i !== messages.length - 1 && messages[i].tarsSelectedWork) {
        messages[i].tarsSelectedWork = null;
        var oldControl = messages[i].querySelector('.next-action-control[data-selected-work="true"]');
        if (oldControl) oldControl.remove();
      }
      addNextActionControl(messages[i]);
    }
    updateAllButtonStates();
  }

  function isElement(node) {
    return node && node.nodeType === 1;
  }

  function isEligibleMessage(node) {
    return isElement(node)
      && node.matches
      && node.matches('.msg.assistant:not(.thinking):not(.streaming)');
  }

  function hasEligibleMessage(node) {
    return isEligibleMessage(node)
      || !!(isElement(node) && node.querySelector && node.querySelector('.msg.assistant:not(.thinking):not(.streaming)'));
  }

  function mutationNeedsRender(mutation) {
    if (mutation.type === 'attributes') {
      return hasEligibleMessage(mutation.target);
    }
    if (mutation.type !== 'childList') return false;
    for (var i = 0; i < mutation.addedNodes.length; i++) {
      if (hasEligibleMessage(mutation.addedNodes[i])) return true;
    }
    return false;
  }

  function scheduleFrame(callback) {
    if (typeof window.requestAnimationFrame === 'function') {
      window.requestAnimationFrame(callback);
      return;
    }
    window.setTimeout(callback, 0);
  }

  var renderScheduled = false;
  function scheduleRender() {
    if (renderScheduled) return;
    renderScheduled = true;
    scheduleFrame(function() {
      renderScheduled = false;
      renderNextActionControls();
    });
  }

  var buttonUpdateScheduled = false;
  function scheduleButtonUpdate() {
    if (buttonUpdateScheduled) return;
    buttonUpdateScheduled = true;
    scheduleFrame(function() {
      buttonUpdateScheduled = false;
      updateAllButtonStates();
    });
  }

  function handleLogMutations(mutations) {
    for (var i = 0; i < mutations.length; i++) {
      if (mutationNeedsRender(mutations[i])) {
        scheduleRender();
        return;
      }
    }
  }

  var log = document.getElementById('log') || document.body;
  var observer = new MutationObserver(handleLogMutations);
  observer.observe(log, {
    attributes: true,
    attributeFilter: ['class'],
    childList: true,
    subtree: true,
  });

  var send = document.getElementById('send');
  if (send) {
    new MutationObserver(scheduleButtonUpdate).observe(send, {
      attributes: true,
      attributeFilter: ['class', 'disabled'],
    });
  }
  renderNextActionControls();
})();
