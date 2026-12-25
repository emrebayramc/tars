function showDeliveryProgress(parent, assessment) {
  if (!parent || !assessment || typeof assessment.deliverable !== 'string') return;
  var details = document.createElement('details');
  details.className = 'delivery-progress';
  details.style.marginTop = '8px';
  details.style.overflowWrap = 'anywhere';
  var summary = document.createElement('summary');
  summary.textContent = 'Delivery: ' + String(assessment.status || 'unassessed').replace(/_/g, ' ')
    + ' (model assessment)';
  details.appendChild(summary);
  function line(text) {
    var row = document.createElement('p');
    row.textContent = text;
    details.appendChild(row);
  }
  line(assessment.deliverable);
  if (assessment.remaining) line('Remaining: ' + assessment.remaining);
  if (Array.isArray(assessment.unapplied_resolutions) && assessment.unapplied_resolutions.length) {
    line('Hold resolutions not recorded: ' + assessment.unapplied_resolutions.length
      + '. Fresh source evidence was not linked; prior holds remain.');
  }
  var counts = Array.isArray(assessment.counts) ? assessment.counts : [];
  if (counts.length) {
    var list = document.createElement('dl');
    counts.forEach(function(count) {
      var label = document.createElement('dt');
      label.textContent = count.name;
      var value = document.createElement('dd');
      value.textContent = (count.value == null ? 'Unknown' : String(count.value))
        + (count.source_linked ? ' (source-linked, not independently verified)' : ' (unverified)')
        + (count.recorded_at ? ' - recorded ' + count.recorded_at : '');
      value.title = (count.source_call_ids || []).join(', ');
      list.appendChild(label);
      list.appendChild(value);
    });
    details.appendChild(list);
  }
  var holds = Array.isArray(assessment.holds) ? assessment.holds.filter(function(item) {
    return item.status === 'held';
  }) : [];
  if (holds.length) {
    var held = document.createElement('details');
    var heading = document.createElement('summary');
    heading.textContent = 'Recorded evidence holds: ' + holds.length;
    held.appendChild(heading);
    holds.forEach(function(hold) {
      var row = document.createElement('p');
      row.textContent = hold.case_id + ': ' + hold.required_observation
        + '\nCoverage: ' + hold.coverage + '\nSources checked: ' + hold.sources_checked.join(', ')
        + '\nUnblocks with: ' + hold.unblock_condition
        + (hold.source_linked ? '\nSource-linked, not independently verified.' : '\nUnverified.');
      row.style.whiteSpace = 'pre-wrap';
      row.title = (hold.source_call_ids || []).join(', ');
      held.appendChild(row);
    });
    details.appendChild(held);
  }
  parent.appendChild(details);
}
