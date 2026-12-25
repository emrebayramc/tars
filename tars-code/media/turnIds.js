(function () {
  window.TARS_TURN_IDS = {
    createBadge: function (turnUid) {
      if (!turnUid) return null;
      var badge = document.createElement('button');
      badge.className = 'turn-id-badge';
      badge.type = 'button';
      badge.textContent = 'Turn ID: ' + turnUid;
      badge.title = 'Copy turn ID';
      badge.addEventListener('click', function (event) {
        event.stopPropagation();
        var vscodeApi = window.TARS_WEBVIEW_API;
        if (vscodeApi) vscodeApi.postMessage({ type: 'copyTurnId', turnUid: turnUid });
      });
      return badge;
    }
  };
}());
