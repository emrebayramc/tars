(function() {
  const api = acquireVsCodeApi();
  let session = '';
  // The list of skills is long, so it starts closed.
  const SKILLS_CLOSED = 'tarsSkillWidget.collapsed.v1';
  if (localStorage.getItem(SKILLS_CLOSED) === null) localStorage.setItem(SKILLS_CLOSED, '1');

  window.addEventListener('tarsSkillImprovementReviewRequested', ({ detail }) => {
    api.postMessage({ type: 'requestSkillImprovementReview', sessionId: session, turnId: detail?.turnId ?? null });
  });
  window.addEventListener('message', ({ data }) => {
    const widgets = window.TARS_STATUS_WIDGETS;
    if (data?.type === 'loadSession') {
      session = data.sessionId || '';
      widgets.setUsageSession(session);
      widgets.renderSessionSideWidgets(data.taskList || [], data.contextInspector || { records: [] },
        data.skills || { active: [], available: [] }, false, data.usage || null);
    } else if (data?.type === 'taskUpdate') widgets.renderTaskWidget(data.tasks || []);
    else if (data?.type === 'contextUpdate') widgets.renderContextWidget(data.contextInspector || { records: [] });
    else if (data?.type === 'skillUpdate') widgets.renderSkillsWidget(data.skills || { active: [], available: [] });
    else if (data?.type === 'usageUpdate') widgets.renderUsageWidget(data.usage || null);
    document.getElementById('noTasks').hidden = [...document.querySelectorAll('body > div')].some(widget => !widget.hidden);
  });
  window.addEventListener('DOMContentLoaded', () => api.postMessage({ type: 'ready' }));
})();
