(function() {
  function bubble(id) {
    var nodes = log.querySelectorAll('.msg.commentary');
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].parentNode === log && nodes[i].dataset.commentaryId === id) return nodes[i];
    }
    var node = document.createElement('div');
    node.className = 'msg assistant commentary';
    node.dataset.commentaryId = id;
    node.dataset.text = '';
    log.appendChild(node);
    return node;
  }

  function place(node) {
    if (node.parentNode !== log) return;
    var after = node.dataset.afterUserTurnUid;
    if (!after) return;
    var users = log.querySelectorAll('.msg.user[data-turn-uid]');
    var anchor = Array.from(users).find(function(user) {
      return user.parentNode === log && user.dataset.turnUid === after;
    });
    if (!anchor) return;
    var next = anchor.nextElementSibling;
    while (next) {
      if (next === node) return;
      if (next.classList.contains('msg') && next.classList.contains('user')) break;
      next = next.nextElementSibling;
    }
    log.insertBefore(node, next);
  }

  function render(id, text, replace, afterUserTurnUid) {
    if (!id || !text) return;
    if (thinking) { thinking.remove(); thinking = null; }
    finalizeProgressBlock();
    progressBlock = null;
    var node = bubble(id);
    if (afterUserTurnUid) node.dataset.afterUserTurnUid = afterUserTurnUid;
    node.dataset.text = replace ? text : node.dataset.text + text;
    node.innerHTML = renderMarkdown(node.dataset.text);
    addCopyButtons(node);
    place(node);
    scrollToBottom();
  }

  window.TARS_COMMENTARY = {
    delta: function(id, text, afterUserTurnUid) { render(id, text, false, afterUserTurnUid); },
    restore: function(messages) {
      (messages || []).forEach(function(message) {
        render(message.id, message.text, true, message.after_user_turn_uid);
      });
    },
    reanchor: function() {
      log.querySelectorAll('.msg.commentary').forEach(place);
    },
    byTurn: function(turns) {
      var result = {};
      (turns || []).forEach(function(turn) {
        result[turn.turn_id] = (turn.extras || {}).commentary_messages || [];
      });
      return result;
    },
    restoreForUser: function(byTurn, message) {
      this.restore((byTurn[message.turn_id] || []).filter(function(item) {
        return item.after_user_turn_uid === message.turn_uid;
      }));
    },
    restoreUnplaced: function(messages) {
      this.restore((messages || []).filter(function(item) { return !item.after_user_turn_uid; }));
    },
  };
})();

window.addEventListener('message', function(event) {
  var message = event.data || {};
  if (message.type !== 'commentary') return;
  var sessionId = message.sessionId || backendSessionId;
  if (sessionId && activeTabId && sessionId !== activeTabId) return;
  if (!busy) setBusy(true);
  markLiveTurnActivity();
  window.TARS_COMMENTARY.delta(message.id, message.delta, message.after_user_turn_uid);
});
