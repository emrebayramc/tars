(function() {
  'use strict';

  /**
   * A background active-turn refresh must not replace streamed content, but a
   * newly opened panel still needs its persisted transcript rendered.
   */
  function shouldPreserveExistingActiveTurnContent(
    background,
    turnActive,
    activeTabMatches,
    hasLiveRestore,
    hasTerminalAssistant,
    hasRenderedContent,
  ) {
    return background &&
      turnActive &&
      activeTabMatches &&
      !hasLiveRestore &&
      !hasTerminalAssistant &&
      hasRenderedContent;
  }

  window.TARS_SESSION_LOAD_REFRESH = { shouldPreserveExistingActiveTurnContent: shouldPreserveExistingActiveTurnContent };
})();
