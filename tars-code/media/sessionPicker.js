(function() {
  function select(sessionSelect, onSelected) {
    var selectedId = sessionSelect.value;
    if (!selectedId) return null;
    sessionSelect.selectedIndex = 0;
    onSelected(selectedId);
    return selectedId;
  }

  window.TARS_SESSION_PICKER = { select: select };
})();
