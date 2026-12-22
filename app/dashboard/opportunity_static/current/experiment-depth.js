import {paperExecution} from './novig-paper-result.js';
import {count, label, link, makeRowClickable, node, pairs, pct, readJSON, table, time, usd} from './workspace-ui.js';
import {novigMultiplier, selection, venue} from './workspace-format.js';
import {t10TrailHref} from './paper-t10-link.js';
import {decisionCutoff, validCutoff} from './research-campaigns.js';
import {bookPrice, tradePrice} from './research-run.js';
import {priceMath} from './price-math.js';
import {priceAudit} from './novig-price-audit.js';

const scenarioTitles={
  quoted:'Quoted price',
  novig_band:'Novig alternates within −250 to +250',
  no_novig_alternates:'Exclude Novig alternates',
  depth:'Full public book size',
};
const states={
  full_size:'Full size',
  partial_size:'Partial size',
  confirmed_empty:'Confirmed empty',
  above_limit:'Price above limit',
  below_ev_floor:'Below EV floor',
  unknown:'Unknown',
};
const cohortTitles={
  line_role:'Main or alternate',odds_band:'Odds band',distance_from_main:'Distance from main (points)',
  family:'Market family',venue:'Venue',
};
const qty=value=>value == null ? '—' : value;
const rate=value=>value == null ? '—' : pct(value);
const money=value=>value == null ? '—' : usd(value);
const bounds={'below_-250':'Below −250','above_+250':'Above +250','-250_to_+250':'−250 to +250'};

const resultReasons={
  ticket_frozen_provider_occurrence_does_not_match_current_schedule:'Result lookup paused: the provider kickoff changed from this ticket’s recorded kickoff.',
  no_durable_experiment_bet_for_provider_occurrence:'No matching ticket occurrence is eligible for automatic result lookup.',
  sporting_result_not_yet_retained:'No matching result evidence has been retained.',
  sporting_result_not_final:'Awaiting a verified final result.',
  sporting_result_correction_window:'Final recorded; scheduled correction checks remain.',
  research_retention_capacity_before_dispatch:'The storage limit prevented the scheduled result check.',
  cancelled:'The game was cancelled. Recorded cancellation evidence remains available.',
  sporting_result_cancelled:'The game was cancelled. Recorded cancellation evidence remains available.',
  sporting_result_canonical_role_mapping_changed:'Participant roles changed. The result needs verification.',
  sporting_result_score_unavailable:'The provider did not supply a usable final score.',
  sporting_result_score_conflict:'The provider supplied conflicting scores.',
};

export function resultCollection(collection) {
  if (!collection) return null;
  const section=node('section',undefined,'experiment-result-status');
  const exhausted=collection.state==='exhausted' &&
    ['sporting_result_correction_window','outcome_request_budget_exhausted','postgame_followup_exhausted'].includes(collection.reason);
  section.append(node('p',exhausted ? (collection.result_id ?
    'Scheduled result checks finished. Retained evidence remains available.' :
    'Scheduled result checks finished without matching final evidence.') : resultReasons[collection.reason] ||
    (collection.reason ? 'Result collection · '+label(collection.reason) :
      collection.result_id ? 'Matching result evidence retained.' : 'Awaiting matching result evidence.')));
  const evidence=node('details');
  evidence.append(node('summary','Result source and recorded occurrence'),pairs({
    'Provider':collection.provider,'Provider event':collection.source_event_id,
    'Recorded kickoff':time(collection.starts_at),'Result checks':label(collection.state),
  }));
  if (typeof collection.evidence_url==='string' &&
      /^\/api\/research\/workspace\/result-evidence\/[a-f0-9]{64}$/.test(collection.evidence_url)) {
    evidence.append(link('Download original result receipt',collection.evidence_url));
  }
  section.append(evidence);
  return section;
}

const venueCoverageStates={
  qualified:'Qualified',
  below_ev:'Below EV floor',
  eligibility_excluded:'Full-size price cleared EV, additional evidence required',
  no_full_size:'No usable full-size offer',
  missing:'Capture unavailable',
  counts_unavailable:'Older receipt · coverage counts unavailable',
  pending:'Awaiting cutoff',
};
const venueCoverageReasons={
  official_occurrence_unobserved:'Official market unobserved',
  official_depth_receipt_unavailable:'Official book receipt unavailable',
  official_executable_depth_unavailable:'Official executable depth unavailable',
  fee_schedule_unverified:'Venue fee could not be verified',
  kalshi_fee_review_unavailable:'Kalshi fee review unavailable',
  polymarket_us_current_terms_unreviewed:'Polymarket US fee terms need review',
  reference_exact_pair_unavailable:'Missing reference prices for the exact line',
  reference_two_trusted_books_required:'Fewer than two trusted reference books',
  official_original_response_unavailable:'Original sportsbook response unavailable',
  official_original_response_mismatch:'Original sportsbook receipt differs from the saved checkpoint',
  experiment_depth_shadow_cutoff:'Official capture missed the cutoff',
  experiment_depth_shadow_capacity:'Original official receipt exceeded the size limit',
  native_book_gap:'Official feed continuity unavailable',
  prophetx_production_affiliate_key_and_tournament_ids_required:'Production affiliate key and tournament IDs required',
  native_odds_outside_band:'Outside the odds band',
  net_ev_below_minimum:'Below EV floor',
  stale:'Stale',
  throttled:'Throttled',
};
const coverageVenue=id=>id==='polymarket_us' ? 'Polymarket US' : venue(id);
const coverageReason=reason=>venueCoverageReasons[reason] || label(reason);
const coverageCount=value=>value==null ? '—' : count(value);
const coverageFamilies={moneyline:'Moneyline',spread:'Spread',total:'Total'};

function coverageReasons(gaps={}, exclusions={}) {
  const values=[...Object.entries(gaps).map(([key,total])=>[key,total,'games']),
    ...Object.entries(exclusions).map(([key,total])=>[key,total,'sides'])]
    .sort((a,b)=>b[1]-a[1] || a[0].localeCompare(b[0]));
  if (!values.length) return '—';
  const details=node('details');
  const display=([key,total,unit])=>`${coverageReason(key)} · ${count(total)} ${total===1 ? unit.slice(0,-1) : unit}`;
  details.append(node('summary',values.slice(0,2).map(display).join(', ')));
  const list=node('ul');
  for (const value of values) {
    list.append(node('li',display(value)));
  }
  details.append(list);
  return details;
}

function coverageTable(headers,rows,title) {
  const result=table(headers,rows);
  result.classList.add('experiment-venue-coverage-table');
  result.tabIndex=0;
  result.setAttribute('role','region');
  result.setAttribute('aria-label',title);
  const roles={table:'table',thead:'rowgroup',tbody:'rowgroup',tr:'row',th:'columnheader',td:'cell'};
  for (const element of result.querySelectorAll('table, thead, tbody, tr, th, td')) {
    element.setAttribute('role',roles[element.localName]);
  }
  return result;
}

export function venueCoverage(coverage) {
  const section=node('section',undefined,'workspace-panel experiment-venue-coverage');
  section.append(node('h3','Venue coverage'));
  if (!coverage.elapsed_games) {
    section.append(node('p','Venue counts will appear after tracked games reach their capture cutoff.','workspace-caption'));
    return section;
  }
  const progress=`${count(coverage.replayed_games)} of ${count(coverage.elapsed_games)} tracked games have an official book replay`;
  const pending=coverage.pending_games ? ` · ${count(coverage.pending_games)} awaiting cutoff` : '';
  section.append(node('p',progress+pending,'workspace-caption'),coverageTable(
    ['Venue','Games with full size','Full size in odds band','Qualified','Selected','Coverage gaps','Exclusions'],
    coverage.venues.map(row=>[
      coverageVenue(row.venue),count(row.games_with_full_size),row.audited_games ? count(row.full_size_in_band_candidates) : '—',
      count(row.qualified_candidates),count(row.selected_tickets),
      [row.missing_games && `${count(row.missing_games)} missing`,row.unknown_games && `${count(row.unknown_games)} unknown`]
        .filter(Boolean).join(' · ') || '—',
      coverageReasons(row.gaps,row.exclusions),
    ]),'Venue coverage summary'),
    node('p','Full-size counts use saved venue audits. Qualified counts use the saved candidate pool before portfolio selection.','workspace-caption'));
  return section;
}

export function gameVenueCoverage(game) {
  const section=node('section',undefined,'workspace-panel experiment-venue-coverage');
  section.append(node('h3',game.title ? 'Venue coverage for '+game.title : 'Venue coverage for this game'),
    node('p',game.target_at ? 'Decision cutoff '+time(game.target_at) : 'Decision cutoff unavailable','workspace-caption'),
    coverageTable(['Venue','Decision','Candidates','Full size in odds band','Qualified','Selected','Exclusions'],
      game.venues.map(row=>[
        coverageVenue(row.venue),venueDecision(row),
        coverageCount(row.observed_candidates),coverageCount(row.full_size_in_band_candidates),
        count(row.qualified_candidates),count(row.selected_tickets),coverageReasons({},row.exclusions),
      ]),'Same-game venue coverage'));
  return section;
}

function venueDecision(row) {
  const decision=node('div',[venueCoverageStates[row.state],row.reason && coverageReason(row.reason)].filter(Boolean).join(' · '));
  for (const [family,reason] of Object.entries(row.family_gaps || {})) {
    decision.append(node('small',`${coverageFamilies[family] || label(family)} · ${coverageReason(reason)}`));
  }
  return decision;
}

const captureStages={
  sportsbook_gap:'SportsGameOdds sportsbook references',
  native_gap:'Official venue books',
};
const captureReasons={
  sportsbook_refused:'Sportsbook capture refused',
  sportsbook_not_captured:'Sportsbook cutoff missed',
  sportsbook_checkpoint_missing:'Saved sportsbook checkpoint missing',
  sportsbook_checkpoint_outside_window:'Sportsbook checkpoint outside its window',
  sportsbook_commit_missing:'Sportsbook commit proof missing',
  sportsbook_commit_invalid:'Sportsbook commit proof invalid',
  sportsbook_commit_late:'Sportsbook checkpoint committed late',
  research_retention_capacity_before_dispatch:'Research storage limit reached before capture',
  experiment_checkpoint_persistence_after_deadline:'Sportsbook capture saved after the cutoff',
  experiment_checkpoint_window_missed:'Sportsbook capture window missed',
  sgo_provider_interval_limit:'SportsGameOdds provider limit reached',
  sgo_account_usage_unreconciled:'SportsGameOdds account usage unreconciled',
  protected_original_entry_capacity:'Protected original response entry limit reached',
  protected_original_byte_capacity:'Protected original response byte limit reached',
  protected_original_disk_floor:'Host storage has insufficient room for the protected response',
  protected_original_manifest_integrity:'Protected original response index failed verification',
  protected_original_payload_integrity:'Protected original response bytes failed verification',
  protected_original_storage_unavailable:'Protected original response storage unavailable',
  native_original_missing:'Original venue receipt missing',
  native_original_invalid:'Original venue receipt missed or did not match cutoff',
  native_shadow_missing:'Official book receipt missing',
  native_shadow_invalid:'Official book receipt missed or did not match cutoff',
  native_shadow_refused:'Official book receipt refused',
};
const cutTime=value=>validCutoff(value) ? decisionCutoff(value) : 'Not recorded';
export const captureReason=code=>code.split('; ').map(part=>captureReasons[part] || coverageReason(part)).join(' · ');

const firstStates={trade:'Paper trade',resting_intent:'Hypothetical resting intent',pass:'Recorded pass',verified_pass:'Verified pass',excluded:'Excluded',
  unevaluated:'Evaluation incomplete',source_failure:'Source failure',
  evidence_failure:'Evidence failure',deadline_miss:'Decision deadline missed'};
const firstStateCounts={trade:['paper trade'],verified_pass:['verified pass','verified passes'],
  resting_intent:['resting intent'],
  excluded:['excluded game'],unevaluated:['incomplete evaluation'],pass:['pass without verification','passes without verification'],
  evidence_failure:['lacked evidence','lacked evidence'],source_failure:['sportsbook capture failure'],
  deadline_miss:['missed the processing deadline','missed the processing deadline']};
const firstReasons={ev_below_floor:'Below the minimum EV',qualified_paper_trade:'Met the experiment rules',
  post_only_intent_recorded:'Fill estimate unknown',
  qualified_dashboard_trade:'Met the experiment rules',
  pregame_window_closed_without_trade:'The pregame window closed without a paper trade',
  pregame_game_invalidated:'The event closed or moved before the trade',
  game_already_has_recorded_bet:'This game already has a recorded bet',
  dashboard_read_window_missed:'Prices could not be checked before the deadline',
  no_nonconflicting_dashboard_trade:'No trade met the rules for this game',
  dashboard_offers_unavailable:'No current matched Dashboard offers at the read',
  dashboard_sizing_failed:'Paper sizing failed for a qualifying Dashboard offer',
  dashboard_evidence_read_timeout:'The committed offer read timed out',
  dashboard_evidence_read_cancelled:'The committed offer read was canceled',
  dashboard_evidence_malformed:'The committed offer evidence could not be read',
  dashboard_offer_seen_unqualified:'Last observed quote did not qualify for a paper fill',
  insufficient_displayed_size:'Insufficient displayed size',quote_expired:'Quote expired before the decision',
  no_usable_official_offer:'No verified official offer',
  official_evidence_not_available_by_deadline:'Official evidence missed the decision deadline',
  first_decision_not_committed_by_deadline:'The decision missed its processing deadline'};
const windowReasons={
  no_accepted_offer:'No accepted venue offer', offer_invalidated:'Offer changed, closed, or lost continuity',
  reference_unavailable:'Exact sportsbook reference unavailable', unverified_main_line:'Full-game main line unverified',
  native_book_confirmation_expired:'Novig book confirmation expired',
  native_book_confirmation_unavailable:'Novig book confirmation unavailable',
  native_book_gap:'Novig book continuity was interrupted',
  native_schedule_changed:'The event schedule changed',
  reference_withdrawn:'A sportsbook side was withdrawn',
  reference_revision_changed:'The exact sportsbook reference changed',
  reference_two_trusted_books_required:'Fewer than two exact sportsbook pairs',
  reference_confirmation_unavailable:'Exact sportsbook confirmation unavailable',
  reference_source_interrupted:'Sportsbook confirmation was interrupted',
  reference_stale:'Sportsbook confirmation expired',
  odds_outside_range:'Odds outside the campaign range', ev_below_minimum:'EV below the campaign threshold',
  fees_or_terms_unverified:'Fees or settlement terms unverified', insufficient_size:'Insufficient size at the posted ask',
  game_occupied:'Game already has a recorded bet', journal_read_failed:'Couldn’t check recorded bets',
  publication_busy:'Couldn’t recheck the offer while new odds were being saved',
};
const firstClock=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',
  hour:'numeric',minute:'2-digit',second:'2-digit',timeZoneName:'short'});
const exactClock=value=>value ? firstClock.format(new Date(value)) : 'Unrecorded';

function firstDecisionRows(rows, campaign) {
  const list=node('ul',undefined,'experiment-first-decision-rows');
  for (const row of rows) {
    const item=node('li');
    item.dataset.firstDecisionGame=row.game_id;
    item.dataset.firstDecisionState=row.state;
    item.dataset.firstDecisionTarget=row.target_at;
    item.dataset.firstDecisionAt=row.decided_at;
    const detail=node('div');
    const reason=firstReasons[row.reason] || captureReason(row.reason);
    detail.append(node('strong',row.title),node('p',`${firstStates[row.evaluation] || firstStates[row.state]} · ${reason}`));
    const resultStatus=resultCollection(row.result_collection);
    if (resultStatus) detail.append(resultStatus);
    const evidence=row.payload?.window_evidence;
    if (evidence?.state==='unobserved' || row.reason==='pregame_window_closed_without_trade' && !evidence) {
      detail.append(node('p','Pregame checks unobserved.'));
    }
    if (row.state!=='trade') for (const [reason, fact] of Object.entries(evidence?.reasons || {})) {
      const label=windowReasons[reason] || firstReasons[reason];
      if (label) detail.append(node('p',fact.revision ? `${fact.count} · ${label}` : label));
    }
    for (const ticket of row.payload?.tickets || []) {
      if (!ticket.venue) continue;
      const posted=ticket.venue==='novig' ? tradePrice(ticket) : ticket.posted_odds;
      const selection=[ticket.label,ticket.line,posted].filter(value=>value!=null).join(' ');
      detail.append(node('p',`${coverageVenue(ticket.venue)} · ${selection} · ${pct(ticket.ev)} EV · ${money(ticket.stake_usd)} paper stake`));
    }
    const observed=row.payload?.board?.observed;
    if (observed) {
      const posted=observed.venue==='novig' ? tradePrice(observed) : observed.posted_odds;
      detail.append(node('p',`${coverageVenue(observed.venue)} · ${selection(observed)} · ${posted} · Last seen ${exactClock(observed.received_at)}`));
      const input = [observed.observed_quantity != null && `${observed.observed_quantity} units recorded at ask`,
        observed.recorded_fair_odds && `Recorded fair odds ${observed.recorded_fair_odds}`].filter(Boolean);
      if (input.length) detail.append(node('small',input.join(' · ')));
      const validUntil=observed.valid_until || observed.confirmation_until;
      if (observed.confirmation_state==='expired' && validUntil && Date.parse(validUntil)<=Date.parse(row.board_read_at)) {
        detail.append(node('small',`Venue confirmation ended ${exactClock(validUntil)}`));
      }
    }
    const audit=node('details');
    const campaignId = row.campaign_id || campaign;
    const basis=row.payload?.quote_deadline_basis;
    const summary=node('summary',basis==='pregame_lifecycle' || basis==='book_and_reference' ? 'View math' : 'Decision details');
    audit.append(summary);
    for (const ticket of row.payload?.tickets || []) {
      const execution=row.paper_executions?.[ticket.id];
      if (execution) detail.append(paperExecution(execution,campaignId));
      if (!['pregame_lifecycle','book_and_reference'].includes(ticket.evidence?.quote_deadline_basis)) continue;
      audit.append(priceMath({posted:ticket.posted_odds, postedProbability:ticket.evidence.posted_probability,
        book:ticket.venue, fair:ticket.fair_odds, fairProbability:ticket.probability, reference:ticket.reference_math,
        side:ticket.side, ev:ticket.ev, fees:true, committed:ticket.cash_commitment_usd,
        winReceipt:ticket.returns?.win, lossReceipt:ticket.returns?.loss, fee:ticket.fee_usd,
        upperBound:ticket.fee_is_upper_bound}));
      if (campaignId && row.payload?.experiment_policy) audit.append(priceAudit(campaignId,ticket.id));
    }
    const intent=row.payload?.post_only;
    if (intent) {
      audit.append(pairs({'Selection':intent.label,'Limit price':novigMultiplier(intent.limit_price) ?? 'Unavailable',
        'Modeled net EV':pct(intent.ev),'Intended native quantity':intent.evidence?.native_quantity,
        'Fill estimate':'Unknown'}));
      if (campaignId) audit.append(priceAudit(campaignId,intent.id));
    }
    audit.append(pairs({
      'Scheduled check':exactClock(row.target_at),'Decision recorded':exactClock(row.decided_at),
      'Decision deadline':exactClock(row.decision_deadline_at),
      ...(row.payload?.source==='dashboard' ? {'Prices checked':exactClock(row.board_read_at || evidence?.checked_at)} :
        {'Odds received':exactClock(row.source_commit_at),'Evidence saved':exactClock(row.official_recorded_at)}),
      ...(row.quote_expires_at ? {[basis==='pregame_lifecycle' ? 'Pregame offer deadline'
        : 'Recorded confirmation cutoff']:exactClock(row.quote_expires_at)} : {}),
    }));
    if (campaignId && row.game_id) audit.append(link('Capture log',t10TrailHref({...row,campaign_id:campaignId})));
    item.append(detail,audit);
    makeRowClickable(item,summary);
    list.append(item);
  }
  return list;
}

function firstDecisionGroups(rows, campaign) {
  const groups=new Map();
  for (const row of rows) {
    if (!groups.has(row.target_at)) groups.set(row.target_at,[]);
    groups.get(row.target_at).push(row);
  }
  return [...groups].flatMap(([target,games])=>[
    node('p','Pregame check '+exactClock(target),'workspace-caption'),firstDecisionRows(games,campaign),
  ]);
}

export function verifiedDecisionWave(rows) {
  const newestTarget=Math.max(...rows.map(row=>Date.parse(row.target_at)));
  return firstDecisionRows(rows.filter(row=>(row.state==='trade' || row.state==='pass') &&
    Date.parse(row.decision_deadline_at)>=newestTarget));
}

function firstDecisionSummary(rows, date, truncated) {
  if (!rows.length) return `No game decisions recorded ${date ? 'for this game date' : 'since yesterday'} (Eastern time).`;
  const totals=Object.fromEntries(Object.keys(firstStateCounts).map(state=>[state,0]));
  for (const {state,evaluation} of rows) totals[evaluation || state]++;
  const values=Object.entries(firstStateCounts).filter(([state])=>state==='trade' || state==='verified_pass' || totals[state])
    .map(([state,labels])=>captureCount(totals[state],...labels));
  const population=Object.values(totals).reduce((sum,value)=>sum+value,0);
  const window=date ? 'for this date' : 'since yesterday';
  return [`${count(population)} recorded decisions ${window}`, ...values,
    truncated && 'Showing the most recent decisions'].filter(Boolean).join(' · ');
}

export function firstDecisions(endpoint,campaign,date,onUnavailable) {
  const section=node('section',undefined,'experiment-capture-health experiment-first-decisions');
  const title=node('h3','Game decisions');
  title.id='experiment-first-decision-title';
  section.setAttribute('aria-labelledby',title.id);
  const status=node('p','Loading game decisions…','workspace-caption');
  status.setAttribute('role','status');
  const outcomes=node('div');
  const skipped=node('details'), skippedTitle=node('summary','Why games were skipped');
  skipped.hidden=true;
  skipped.append(skippedTitle);
  const earlier=node('details'), earlierTitle=node('summary','Earlier games');
  earlier.append(earlierTitle);
  earlier.hidden=true;
  const source=node('details');
  const audit=link('Download decision records (JSON)',endpoint);
  audit.download='predict-game-decisions.json';
  source.hidden=true;
  source.append(node('summary','Source records'),audit);
  section.append(title,status,outcomes,skipped,earlier,source);
  let request, closed=false, rendered=null, known=new Set(), timer;
  async function refresh() {
    if (closed || request || document.hidden || !section.isConnected) return;
    clearTimeout(timer);
    const active=new AbortController();
    request=active;
    try {
      const signal=AbortSignal.any([active.signal,AbortSignal.timeout(5000)]);
      const value=await readJSON(endpoint,{signal});
      if (closed || request!==active) return;
      if (value.campaign_id!==campaign || !Array.isArray(value.decisions) ||
          value.decisions.some(row=>!Number.isFinite(Date.parse(row.decision_deadline_at)))) throw Error();
      const rows=value.decisions;
      const message=firstDecisionSummary(rows,date,value.truncated);
      if (status.textContent!==message) status.textContent=message;
      source.hidden=false;
      const identities=rows.map(({game_id,schedule_id,target_at,decided_at})=>JSON.stringify([game_id,schedule_id,target_at,decided_at]));
      const revision=JSON.stringify([identities,rows.map(row=>row.result_collection || null)]);
      if (rendered===revision) return;
      const latest=Date.parse(rows[0]?.target_at), current=[], previous=[];
      for (const [index,row] of rows.entries()) {
        const fresh=rendered!==null && !known.has(identities[index]);
        const overlaps=latest<=Date.parse(row.decision_deadline_at);
        (fresh || overlaps ? current : previous).push(row);
      }
      rendered=revision;
      known=new Set(identities);
      const evaluated=row=>row.state==='trade' || ['verified_pass','resting_intent'].includes(row.evaluation);
      const decided=current.filter(evaluated);
      const failed=current.filter(row=>!evaluated(row));
      outcomes.replaceChildren(...firstDecisionGroups(decided,campaign));
      skipped.hidden=!failed.length;
      skipped.replaceChildren(skippedTitle,...firstDecisionGroups(failed,campaign));
      earlier.hidden=!previous.length;
      earlier.replaceChildren(earlierTitle,...(previous.length ? [firstDecisionRows(previous,campaign)] : []));
    } catch(error) {
      if (closed || request!==active) return;
      if (error.status===404) return onUnavailable();
      const message=rendered===null ? 'Game decisions are temporarily unavailable.' : 'Showing the last saved decisions. Refresh is temporarily unavailable.';
      if (status.textContent!==message) status.textContent=message;
    } finally {
      if (request===active) request=null;
      if (!closed) timer=window.setTimeout(refresh,5000);
    }
  }
  document.addEventListener('visibilitychange',refresh);
  return {section,refresh,close:()=>{
    closed=true;
    request?.abort();
    clearTimeout(timer);
    document.removeEventListener('visibilitychange',refresh);
    section.remove();
  }};
}

function captureCount(value,singular,plural=singular+'s') {
  return `${count(value)} ${value===1 ? singular : plural}`;
}

function captureGroup(group,gameHref) {
  const item=node('li'), games=node('ul',undefined,'experiment-capture-games');
  item.append(node('h4',`T−10 ${cutTime(group.target_at)} · ${captureCount(group.counts.issues,'gap')}`));
  if (group.deadline_at && group.deadline_at!==group.target_at) {
    item.append(node('p','Capture deadline '+cutTime(group.deadline_at),'workspace-caption'));
  }
  for (const game of group.examples || []) {
    const row=node('li');
    const source=game.source==='sportsgameodds' ? captureStages.sportsbook_gap
      : game.source ? coverageVenue(game.source) : captureStages[game.state];
    const stage=game.detail && game.detail!==game.reason ? captureReason(game.detail) : null;
    const description=[game.league,source,game.reason ? captureReason(game.reason) : 'Reason unrecorded',stage];
    const destination=gameHref(game);
    row.append(node('strong',game.title || 'Tracked game'),node('p',description.filter(Boolean).join(' · '),'workspace-caption'));
    if (destination) row.append(link('Open saved game',destination));
    games.append(row);
  }
  if (games.childElementCount) item.append(games);
  return item;
}

export function captureHealth(endpoint,campaign,gameHref,{poll=true}={}) {
  const section=node('section',undefined,'experiment-capture-health');
  const heading=node('h3','T−10 capture health');
  heading.id='experiment-capture-health-title';
  section.setAttribute('aria-labelledby',heading.id);
  const header=node('header'), period=node('label'), range=node('select');
  period.append(node('span','Capture history'),range);
  range.append(new Option('Last 24 hours','24'),new Option('Last 7 days','168'));
  header.append(heading,period);
  const status=node('p',undefined,'experiment-capture-status'), windowClock=node('p',undefined,'workspace-caption');
  status.setAttribute('role','status');
  const notice=node('p',undefined,'workspace-caption');
  const issues=node('details'), groups=node('ol',undefined,'experiment-capture-groups');
  const reasonTotals=node('ul',undefined,'experiment-capture-games');
  issues.append(node('summary','Affected games'),groups,reasonTotals);
  const venues=node('details'), venueRows=node('div');
  venues.append(node('summary','Venue coverage in this window'),venueRows);
  const limited=node('p',undefined,'workspace-caption');
  const evidence=link('Open capture audit JSON',endpoint+'?hours=24');
  section.append(header,status,windowClock,notice,issues,venues,limited,evidence);

  const saved=new Map();
  let request, closed=false, hadIssue=false, presentedHours, groupKey, venueKey;
  function show(value, pending=false) {
    const usable=value?.available===true, totals=value?.counts;
    const issue=Boolean(usable && totals?.issues), empty=Boolean(usable && value.empty);
    const pendingEvidence=totals?.pending_evidence || 0;
    const open=(totals?.open || 0)-pendingEvidence;
    section.dataset.state=issue ? 'issue' : usable ? 'known' : 'unknown';
    const message=empty ? 'No tracked games reached a T−10 check in this window.'
      : usable ? [
        issue ? captureCount(totals.issues,'capture gap') : 'No capture gaps recorded',
        captureCount(totals.tracked,'tracked game'),
        captureCount(totals.healthy,'healthy check'),
        totals.saved && captureCount(totals.saved,'published replay'),
        open>0 && captureCount(open,'open check'),
        pendingEvidence && `${count(pendingEvidence)} awaiting saved evidence`,
        totals.cancelled && captureCount(totals.cancelled,'cancelled check'),
      ].filter(Boolean).join(' · ')
      : pending ? 'Reading T−10 capture health…' : 'T−10 capture health is unavailable.';
    if (status.textContent!==message) status.textContent=message;
    windowClock.hidden=!usable;
    if (usable) windowClock.textContent=`${cutTime(value.window.start_at)} to ${cutTime(value.window.end_at)} · Checked ${cutTime(value.as_of)}`;
    issues.hidden=!issue;
    const rangeChanged=presentedHours!==range.value;
    if (rangeChanged || (issue && !hadIssue)) issues.open=issue;
    const affected=issue ? value.groups.filter(group=>group.counts.issues>0) : [];
    const keys=JSON.stringify(affected);
    if (keys!==groupKey) {
      groups.replaceChildren(...affected.map(group=>captureGroup(group,gameHref)));
      groupKey=keys;
    }
    const audits=usable ? (value.venue_evidence || {}) : {};
    const auditKey=JSON.stringify(audits);
    venues.hidden=!Object.keys(audits).length;
    if (auditKey!==venueKey && !venues.hidden) {
      const venueIds=['novig','kalshi','polymarket_us',...(audits.prophetx ? ['prophetx'] : [])];
      venueRows.replaceChildren(coverageTable(['Venue','Audited games','Captured candidates','Recorded gaps'],
        venueIds.map(id=>[coverageVenue(id),coverageCount(audits[id]?.audited_games),
          coverageCount(audits[id]?.observed_candidates),coverageReasons(audits[id]?.source_gaps)]),
        'Venue capture coverage by range'));
      venueKey=auditKey;
    }
    const omitted=value?.truncated;
    limited.hidden=!usable || !omitted || !Object.values(omitted).some(Boolean);
    const reasons=Object.entries(value?.reason_counts || {});
    reasonTotals.hidden=!issue || !omitted?.examples || reasons.length===0;
    if (!reasonTotals.hidden) {
      reasonTotals.replaceChildren(...reasons.sort((a,b)=>b[1]-a[1]).map(([code,total])=>
        node('li',`${captureReason(code)} · ${captureCount(total,'gap')}`)));
    }
    if (!limited.hidden) limited.textContent=omitted.counts
      ? 'Coverage was capped. The counts and affected games shown cover the checks retrieved.'
      : 'The report reached its display limit for cutoffs or affected games.';
    const evidenceURL=new URL(endpoint,window.location.origin);
    evidenceURL.searchParams.set('hours',range.value);
    evidence.href=evidenceURL.toString();
    evidence.hidden=!usable;
    hadIssue=issue;
    presentedHours=range.value;
  }

  async function refresh() {
    if (closed || !section.isConnected || document.hidden || request) return;
    const hours=Number(range.value), active=new AbortController();
    request=active;
    try {
      const value=await readJSON(endpoint+'?hours='+hours,{
        signal:AbortSignal.any([active.signal,AbortSignal.timeout(12000)]),
      });
      if (closed || request!==active) return;
      if (value?.campaign_id!==campaign || value.hours!==hours || value.available!==true ||
          !value.window || !value.counts || !Array.isArray(value.groups)) throw Error('Capture health unavailable');
      saved.set(hours,value);
      notice.hidden=true;
      show(value);
    } catch {
      if (closed || request!==active) return;
      const previous=saved.get(hours);
      show(previous);
      notice.hidden=!previous;
      if (previous) notice.textContent='Refresh unavailable. Showing the last successful audit for this window.';
    } finally {
      if (request===active) request=null;
    }
  }

  range.onchange=()=>{
    request?.abort();
    request=null;
    notice.hidden=true;
    show(saved.get(Number(range.value)),true);
    void refresh();
  };
  show(undefined,true);
  notice.hidden=true;
  const interval=poll && window.setInterval(refresh,30000);
  if(poll) document.addEventListener('visibilitychange',refresh);
  return {section,refresh,close:()=>{
    closed=true;
    request?.abort();
    if(interval) window.clearInterval(interval);
    document.removeEventListener('visibilitychange',refresh);
    section.remove();
  }};
}

function disposition(depth) {
  const reason=depth.selection_exclusion || depth.reason;
  return [states[depth.status] || label(depth.status),reason && (depth.status==='unknown' || !depth.eligible) ? label(reason) : null]
    .filter(Boolean).join(' · ');
}

export function depthTrade(depth) {
  return pairs({
    'Public book disposition':disposition(depth),
    'Intended stake at quoted price':money(depth.intended_stake_usd),
    'Displayed native quantity within limit':qty(depth.available_native_quantity),
    'Displayed purchase value within limit':money(depth.available_purchase_usd),
    'Average modeled fill price':bookPrice(depth.modeled_average_price, depth.venue),
    'Modeled fees':money(depth.modeled_fee_usd),
    'Modeled winning profit':money(depth.modeled_win_profit_usd),
  });
}

function supportColumns(row) {
  return [count(row.targeted_picks),count(row.usable_books),count(row.full_size),
    rate(row.full_size_per_target),rate(row.full_size_per_usable),rate(row.stake_weighted_displayed_capacity)];
}

export function depthComparison(analysis, followup) {
  const section=node('section',undefined,'experiment-totals');
  const original=analysis.scenarios.quoted;
  const targeted=original.targeted_picks;
  const missingBooks=targeted-original.usable_books;
  section.append(node('h3','Public book comparison'),
    node('p',`${analysis.scope} · ${count(analysis.frozen_game_decisions)} frozen games · ${count(analysis.venue_receipt_games)} games with book receipts.`,
      'workspace-caption'),
    node('p',`${count(original.full_size)} of ${count(targeted)} quoted picks had full displayed size. ${count(original.usable_books)} picks had usable evidence.${missingBooks ? ` Coverage is partial for this comparison, with ${count(missingBooks)} unknown.` : ''} Public book size is displayed capacity. Actual fills remain unknown.`,
      'workspace-caption'));
  section.append(node('p','Stake-weighted capacity uses the displayed gross win amount up to $25. Truncated books contribute only their observed levels.',
    'workspace-caption'));
  const headers=['Picks','Usable books','Full size','Full / picks','Full / usable','Stake-weighted displayed capacity'];
  section.append(table(['Policy',...headers,'Replacements','Games without a pick','Expected paper profit'],
    Object.entries(analysis.scenarios).map(([name,row])=>[
      scenarioTitles[name],...supportColumns(row),count(row.replacements),count(row.games_without_pick),money(row.expected_profit_usd),
    ])));
  const metrics=analysis.request_metrics;
  const operations=node('details');
  operations.append(node('summary','T−10 capture and public requests'),pairs({
    'Original T−10 captures':count(analysis.capture_states.captured ?? 0),
    'Retrospectively reconstructed':count(analysis.capture_states.reconstructed ?? 0),
    'Public book requests':count(metrics.public_requests),
    'Public catalog preparation requests':count(metrics.preparation_requests),
    'Oldest response at decision cutoff':metrics.max_response_age_seconds == null ? '—' : `${metrics.max_response_age_seconds}s`,
    'Longest recorded request':metrics.max_request_latency_ms == null ? '—' : `${metrics.max_request_latency_ms} ms`,
    'Games with later recheck':count(followup?.games ?? 0),
    'Later sides with inconclusive cache reuse':count(followup?.cache_reuse_sides ?? 0),
    'Later observation delay':followup?.games ? `${followup.min_observed_delay_seconds}–${followup.max_observed_delay_seconds}s` : '—',
  }));
  section.append(operations);
  const details=node('details');
  details.append(node('summary','Capacity by quote cohort'));
  for (const [cohort,rows] of Object.entries(analysis.cohorts)) {
    if (!Object.keys(rows).length) continue;
    details.append(node('h4',cohortTitles[cohort]),table([cohortTitles[cohort],...headers],
      Object.entries(rows).map(([key,row])=>[bounds[key] || label(key),...supportColumns(row)])));
  }
  const missing=Object.entries(original.unknown_reasons);
  if (missing.length) details.append(node('h4','Unknown depth on quoted picks'),
    table(['Reason','Picks'],missing.map(([reason,total])=>[label(reason),count(total)])));
  const controls=Object.entries(analysis.main_line_controls.dispositions);
  if (controls.length) details.append(node('h4','Same-game Novig main line controls'),
    table(['Disposition','Controls'],controls.map(([state,total])=>[states[state],count(total)])));
  section.append(details);
  return section;
}

export function depthCandidates(candidates) {
  const section=node('details',undefined,'experiment-totals');
  const content=node('section');
  section.append(node('summary',`Public book observations (${count(candidates.length)})`),content);
  section.addEventListener('toggle',()=>{
    if (!section.open || content.hasChildNodes()) return;
    if (!candidates.length) {
      content.append(node('p','Candidate observations will be listed when a frozen report is available.'));
      return;
    }
    const filter=node('select');
    const caption=node('label','Public book disposition');
    caption.append(filter);
    filter.append(new Option('All dispositions','all'), ...Object.entries(states).map(([id,title])=>new Option(title,id)));
    const observations=node('div');
    content.append(caption,observations);
    const pageSize=30;
    let page=0;
    function paint() {
      const selected=filter.value==='all' ? candidates : candidates.filter(row=>row.depth.status===filter.value);
      const start=page*pageSize;
      const rows=selected.slice(start,start+pageSize);
      const previous=node('button','Previous'), next=node('button','Next');
      previous.type=next.type='button';
      previous.disabled=page===0;
      next.disabled=start+pageSize>=selected.length;
      previous.onclick=()=>{page-=1;paint();};
      next.onclick=()=>{page+=1;paint();};
      const controls=node('div',undefined,'workspace-links');
      const status=node('span',selected.length ? `${count(start+1)}–${count(start+rows.length)} of ${count(selected.length)}` : 'No matching observations');
      status.setAttribute('role','status');
      controls.append(previous,status,next);
      observations.replaceChildren(table(
        ['Date (ET)','Game and selection','Venue','Frozen entry price','Intended stake','Native quantity at limit',
          'Modeled price','Fee','Disposition'],
        rows.map(({depth,...row})=>[
          row.game_date,[row.game_title,row.label,row.line].filter(Boolean).join(' · '), label(row.venue),
          tradePrice({...row,depth}),money(depth.intended_stake_usd),qty(depth.available_native_quantity),
          bookPrice(depth.modeled_average_price, row.venue),money(depth.modeled_fee_usd),disposition(depth),
        ])),controls);
    }
    filter.onchange=()=>{page=0;paint();};
    paint();
  });
  return section;
}

export function depthDecisions(decisions) {
  const section=node('details',undefined,'experiment-totals');
  section.append(node('summary','Selected quotes by game and policy'));
  section.addEventListener('toggle',()=>{
    if (!section.open || section.childElementCount>1) return;
    if (!decisions.length) {
      section.append(node('p','No frozen game decisions are available.'));
      return;
    }
    section.append(table(['Date (ET)','Game',...Object.values(scenarioTitles)],decisions.map(game=>[
      game.game_date,game.game_title,...Object.keys(scenarioTitles).map(name=>{
        const pick=game.picks[name];
        if (!pick) return '—';
        const selection=[pick.label,pick.line].filter(Boolean).join(' ');
        return [selection,label(pick.venue),tradePrice(pick),money(pick.cash_commitment_usd)].join(' · ');
      }),
    ])));
  });
  return section;
}
