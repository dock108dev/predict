import {byId, evidenceReturn, link, node, pairs, readJSON} from './workspace-ui.js';
import {venue} from './workspace-format.js';
import {t10TrailLink} from './paper-t10-link.js';
import {assessmentEvidence, assessmentOutcome, protectedCaptureEvidence} from './paper-t10-evidence.js';

const query = new URLSearchParams(location.search);
query.delete('section');
const back = evidenceReturn(query.get('back'), 'support');
query.delete('back');
if (back) {
  document.querySelector('.board-heading').append(link('Return to Support',back));
}
const status = byId('trail-status');
const retry = byId('trail-retry');
const readFailures = {
  dashboard_evidence_read_timeout: 'The committed offer read timed out',
  dashboard_evidence_read_cancelled: 'The committed offer read was canceled',
  dashboard_evidence_malformed: 'The committed offer evidence could not be read',
};
const exactClock = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York', month: 'short', day: 'numeric', year: 'numeric',
  hour: 'numeric', minute: '2-digit', second: '2-digit',
  fractionalSecondDigits: 3, timeZoneName: 'short',
});

function clock(value) {
  return value && Number.isFinite(Date.parse(value)) ? exactClock.format(new Date(value)) : 'Unrecorded';
}

function disposition(value) {
  return value ? readFailures[value] ?? value.replaceAll('_', ' ') : 'Unrecorded';
}

function section(title, values) {
  const element = node('section');
  const known = Object.entries(values).filter(([,value])=>value != null && value !== 'Unrecorded' && value !== '—');
  element.append(node('h3', title), known.length ? pairs(Object.fromEntries(known)) : node('p','No saved evidence for this step.'));
  return element;
}

function bookAttempts(attempts) {
  const details = node('details');
  details.append(node('summary', 'Novig book requests'));
  for (const [market, selected, started, response, status, valid, reason] of attempts) {
    details.append(section(market, {
      'Selected': clock(selected),
      'Request started': clock(started),
      'Response': clock(response),
      'HTTP status': status,
      'Valid until': clock(valid),
      'Disposition': reason ? disposition(reason) : '—',
    }));
  }
  return details;
}

function trail(row, open) {
  const entry = node('details', undefined, 'workspace-card');
  entry.open = open;
  const outcome = assessmentOutcome(row.assessment_state) || disposition(row.assessment_state);
  entry.append(
    node('summary', [row.title || row.source_event_id, clock(row.target_at), outcome].join(' · ')),
    section('Decision', {
      'Target': clock(row.target_at),
      'Terminal decision read': clock(row.decision_read_at),
      'Decision committed': clock(row.decision_committed_at),
      'Posted price': row.posted_odds ?? 'Unrecorded',
      'Confirmation': disposition(row.confirmation_state),
      'Valid until': clock(row.valid_until),
      'Result': row.decision_reason ? disposition(row.decision_reason) : '—',
      'Missing stage': row.missing_stage ? disposition(row.missing_stage) : '—',
    }),
    section('Sportsbook', {
      'Receipt': clock(row.sportsbook_received_at),
      'Working write': clock(row.sportsbook_written_at),
      'Writer disposition': disposition(row.working_disposition),
    }),
    section('Venue', {
      'Venue': row.venue ? venue(row.venue) : 'Unrecorded',
      'Last selected market': row.request_market_id || row.market_id,
      'Selected': clock(row.request_selected_at),
      'Request started': clock(row.request_started_at),
      'Response': clock(row.response_at),
      'HTTP status': row.http_status,
      'Request did not start': row.not_started_reason ? disposition(row.not_started_reason) : '—',
    }),
    section('Working offer', {
      'Match': disposition(row.match_status),
      'Market': row.market_id,
      'Revision': row.offer_revision,
      'Committed': clock(row.offer_committed_at),
    }),
    section('Identity', {
      'Campaign': row.campaign_id,
      'Schedule revision': row.schedule_id,
      'SportsGameOdds event ID': row.source_event_id,
    }),
  );
  const decision = entry.querySelector('section');
  const capture = protectedCaptureEvidence(row.protected_capture, clock, disposition);
  decision.after(...assessmentEvidence(row, clock, disposition), ...(capture ? [capture] : []));
  if (row.book_attempts?.length) entry.append(bookAttempts(row.book_attempts));
  if (!open) {
    const bookmark = t10TrailLink(row);
    bookmark.textContent = 'Open this decision trail';
    entry.append(bookmark);
  }
  return entry;
}

async function loadTrail() {
  retry.hidden = true;
  status.textContent = 'Loading T−10 records…';
  try {
    const {rows, truncated} = await readJSON('/api/admin/t-10?' + query, {
      signal: AbortSignal.timeout(7000),
    });
    status.textContent = !rows.length ? 'No T−10 trail has been recorded for this selection.' :
      truncated ? `Showing the most recent ${rows.length} T−10 records.` : '';
    byId('trail-results').replaceChildren(...rows.map(row => trail(row, rows.length === 1)));
  } catch (error) {
    status.textContent = [401,403].includes(error.status) ? 'Access denied. Sign in as the owner to inspect saved evidence.' :
      error.name === 'TimeoutError' ? 'The T−10 trail took too long to load.' : error.message;
    retry.hidden = false;
  }
}

byId('trail-event').value = query.get('event_id') || '';
retry.onclick = loadTrail;
void loadTrail();
