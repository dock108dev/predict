import {link, node, pairs} from './workspace-ui.js';

const outcomes = {
  assessed_in_window_no_qualifying_offer: 'Assessed in window, no qualifying offer',
  assessment_finished_after_kickoff: 'Assessment finished after kickoff',
  assessed_with_qualifying_offer: 'Qualifying offer assessed',
  awaiting_assessment: 'Awaiting assessment',
  committed_input_read_failed: 'Committed input read failed',
  decision_recorded: 'Decision recorded',
  game_occupied: 'Game already has a recorded bet',
  qualified_and_committed: 'Qualified and committed',
  schedule_superseded: 'Schedule superseded',
  window_closed_with_no_recorded_assessment: 'Window closed with no recorded assessment',
};

export const assessmentOutcome = state => outcomes[state];

function revisionLink(revision, game) {
  const query = new URLSearchParams({section:'data-flow',revision,game});
  if (new URLSearchParams(location.search).get('section') === 't-10') {
    query.set('back',location.pathname + location.search);
  }
  const target = link('Trace offer revision ' + revision.slice(0,12) + '…', '/admin?' + query);
  target.setAttribute('aria-label','Trace offer revision ' + revision);
  target.title = revision;
  return target;
}

function assessmentBlock(title, sample, clock, describe, game) {
  const block = node('section');
  const {assessment, clocks, reasons} = sample;
  const {selected} = assessment;
  const values = {
    [clocks ? 'Assessment finished' : 'Retained assessment read']: clock(sample.checked_at),
    'Dispatcher woke': clocks?.woke_at && clock(clocks.woke_at),
    'Due occurrence selected': clocks?.due_selected_at && clock(clocks.due_selected_at),
    'Read snapshot': clocks?.snapshot_at && clock(clocks.snapshot_at),
    'Input read started': clocks?.input_read_started_at && clock(clocks.input_read_started_at),
    'Input read finished': clocks?.input_read_finished_at && clock(clocks.input_read_finished_at),
    'Matched offers screened': assessment.matched,
    'With usable reference': assessment.with_reference,
    'Verified main lines': assessment.main,
    'Current Production quotes': assessment.current_production_count,
    'Qualifying offers': assessment.qualified,
    'Book revision': selected?.book_revision,
    'Venue book received': selected?.book_received_at && clock(selected.book_received_at),
    'Reference book': selected?.reference_book,
    'Reference as of': selected?.reference_as_of && clock(selected.reference_as_of),
    'Commit authority recheck': selected?.authority && describe(selected.authority),
  };
  block.append(node('h3', title),
    pairs(Object.fromEntries(Object.entries(values).filter(([, value]) => value != null))));
  const revision = selected?.revision ?? assessment.example?.revision;
  if (revision) block.append(revisionLink(revision, game));
  if (Object.keys(reasons ?? {}).length) {
    const exclusions = node('ul');
    for (const [reason, fact] of Object.entries(reasons)) {
      const item = node('li', (fact.count ?? fact) + ' · ' + describe(reason));
      if (fact.revision && fact.revision !== revision) item.append(' ', revisionLink(fact.revision, game));
      exclusions.append(item);
    }
    block.append(exclusions);
  }
  return block;
}

export function assessmentEvidence(row, clock, describe) {
  const blocks = [];
  const first = row.first_assessment;
  const latest = row.latest_assessment;
  const block = (title, sample) => assessmentBlock(title, sample, clock, describe, row.game_id);
  if (latest && first?.checked_at === latest.checked_at) {
    blocks.push(block('First and latest material assessment', latest));
  } else {
    if (first) blocks.push(block('First assessment', first));
    if (latest) blocks.push(block(first ? 'Latest material assessment' : 'Retained assessment', latest));
  }
  if (row.latest_read_failure) {
    blocks.push(block('Latest committed input read failure', row.latest_read_failure));
  }
  const disposition = row.latest_window_disposition;
  if (disposition) blocks.push(block('Window disposition', disposition));
  if (row.production_disposition) {
    const production = node('section');
    const current = row.first_current_production;
    production.append(node('h3', 'Novig Production'), pairs({
      'Disposition': describe(row.production_disposition),
      'Published': current && clock(current.published_at),
      'Visible to decision read': current && clock(current.visible_at),
      'Book valid until': current && clock(current.book_until),
      'Sportsbook evidence valid until': current && clock(current.reference_until),
    }));
    if (current) production.append(revisionLink(current.revision, row.game_id));
    blocks.push(production);
  }
  return blocks;
}

export function protectedCaptureEvidence(capture, clock, describe) {
  if (!capture) return null;
  const block = node('section');
  const values = {
    'Target': capture.target_at && clock(capture.target_at),
    'Deadline': capture.deadline_at && clock(capture.deadline_at),
    'Capture state': capture.state && describe(capture.state),
    'Window': capture.disposition === 'deadline_elapsed' ? 'Capture deadline elapsed' : null,
    'Reason': capture.reason && describe(capture.reason),
    'Account check': capture.account_admission?.fact && describe(capture.account_admission.fact),
    'Usage observed': capture.account_admission?.usage_observed_at && clock(capture.account_admission.usage_observed_at),
    'Usage requested': capture.usage_requested_at && clock(capture.usage_requested_at),
    'Usage ready': capture.usage_ready_at && clock(capture.usage_ready_at),
    'Attempt failed': capture.failed_at && clock(capture.failed_at),
    'Attempt recorded': capture.recorded_at && clock(capture.recorded_at),
    'Pull ID': capture.pull_id,
    'Request dispatched': capture.dispatched == null ? null : capture.dispatched ? 'Yes' : 'No',
  };
  block.append(node('h3', 'Protected SportsGameOdds capture'),
    pairs(Object.fromEntries(Object.entries(values).filter(([, value]) => value != null))));
  return block;
}
