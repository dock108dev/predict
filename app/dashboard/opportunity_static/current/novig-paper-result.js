import {link,node,pairs,pct} from './workspace-ui.js';
import {dateTime,number} from './workspace-format.js';

const states={
  pending:'Waiting for Paper checks',
  not_reached:'Not reached',
  skipped:'Skipped',
  submitted:'Submitted',
  filled:'Filled',
  rejected_unfilled:'Rejected unfilled',
  awaiting_reconciliation:'Awaiting reconciliation',
};

const reasons={
  paper_stopped:'Paper execution was stopped.',
  stopped:'Paper execution was stopped.',
  expired:'The order deadline elapsed.',
  paper_campaign_expired:'The saved campaign expired.',
  paper_campaign_retired:'The campaign ended before this order was submitted.',
  paper_exposure_limit:'The order would exceed the open exposure or daily loss limit.',
  paper_cutoff_elapsed:'The pregame cutoff elapsed.',
  paper_occurrence_rescheduled:'The saved schedule changed.',
  paper_collection_stopped:'Collection or the Novig source was stopped.',
  paper_source_identity_unverified:'The frozen ticket lacks verified event identity or payout terms.',
  paper_source_market_changed:'The original market changed or closed.',
  paper_source_offer_unavailable:'The original offer is unavailable.',
  paper_quote_authority_unpinned:'The saved decision predates exact quote approval.',
  paper_source_book_stale:'The Production book confirmation expired.',
  paper_source_book_sequence_regressed:'The Production book sequence is older than the approved quote.',
  paper_source_price_changed:'The Production ask changed after the decision.',
  paper_source_depth_unavailable:'The full size is no longer supported on Production.',
  paper_source_economics_changed:'Production no longer supports the approved cost and return.',
  paper_source_ev_at_or_below_minimum:'The current Production EV is at or below the required threshold.',
  paper_source_execution_unavailable:'The Production quote lost execution authority.',
  paper_reference_stale:'The frozen reference expired.',
  paper_reference_changed:'The exact sportsbook reference changed.',
  paper_reference_unverified:'The reference could not be confirmed at send time.',
  paper_event_ambiguous:'More than one Paper event matched.',
  paper_event_unavailable:'The exact Paper event is unavailable.',
  paper_event_changed:'The Paper event changed or closed.',
  paper_participant_roles_unverified:'Paper did not confirm home and away.',
  paper_participant_roles_conflict:'Paper team roles could not be matched to the frozen ticket.',
  paper_market_ambiguous:'More than one Paper market matched the ticket.',
  paper_exact_market_unavailable:'Paper did not confirm the same side, line, period and settlement terms.',
  paper_market_changed:'The exact Paper market changed or closed.',
  paper_book_identity_unverified:'The Paper book could not be verified against the exact market.',
  paper_publication_stale:'The Paper quote or catalog evidence was stale.',
  paper_evidence_expired:'The Paper quote or reference expired before dispatch.',
  paper_evidence_expired_before_post:'The Paper quote or reference expired before the order was sent.',
  paper_insufficient_depth:'Paper showed too little depth for the full order.',
  paper_odds_outside_range:'Paper odds were outside the experiment bounds.',
  paper_fee_terms_unverified:'Paper fees could not be verified.',
  paper_ev_at_or_below_minimum:'After-fee EV was at or below the required threshold.',
  paper_price_movement_limit:'The Paper price exceeded the approved limit.',
  paper_effective_price_worse:'The Paper price including the fee bound exceeded the approved effective price.',
  paper_cost_ceiling:'The full order exceeded the ticket or configured spending limit.',
  paper_reconciliation_hold:'An earlier Paper attempt still needs reconciliation.',
  paper_signed_confirmation_pending:'Waiting for the signed order and fills.',
  paper_fok_inconsistent:'Signed evidence showed an inconsistent fill-or-kill result.',
  paper_fok_rejected:'Novig rejected the fill-or-kill order.',
  paper_fok_canceled:'Novig canceled the order without a fill.',
  paper_connection_unavailable:'The server could not open the Paper connection.',
  paper_catalog_or_book_unavailable:'The Paper catalog or book could not be read.',
  paper_candidates_exhausted:'No remaining candidate qualified for Paper.',
};

const cash=new Intl.NumberFormat('en-US',{
  style:'currency',currency:'USD',minimumFractionDigits:2,maximumFractionDigits:5,
});

function candidateChecks(attempts) {
  const details=node('details');
  const list=node('ol');
  details.append(node('summary',`Candidate checks (${attempts.length})`),list);
  for (const attempt of attempts) {
    const item=node('li');
    const reason=attempt.reason && (reasons[attempt.reason] || attempt.reason.replaceAll('_',' '));
    item.append(node('strong',attempt.selection || 'Selection unavailable'));
    item.append(pairs({
      'Production after-fee EV':pct(attempt.production_ev),
      'Paper after-fee EV':pct(attempt.paper_ev),
      'Result':reason || states[attempt.status] || 'Checked',
    }));
    if (attempt.revision) {
      const revision=node('code',attempt.revision.slice(0,12));
      revision.title=attempt.revision;
      const source=node('p','Board revision ');
      source.append(revision);
      item.append(source);
    }
    list.append(item);
  }
  return details;
}

export function paperExecution(result,campaignId) {
  const section=node('section',undefined,'experiment-paper-execution');
  section.dataset.novigPaperStatus=result.status;
  section.append(node('h3','Novig Paper · '+(states[result.status] || result.status)));
  if (result.reason) section.append(node('p',reasons[result.reason] || result.reason.replaceAll('_',' ')));
  if (result.selected_candidate?.selection) {
    section.append(pairs({'Paper selection':result.selected_candidate.selection}));
  }
  const preflight=result.preflight;
  if (preflight?.paper_ev!=null) {
    const ev={
      'Production after-fee EV':pct(preflight.dashboard_ev),
      'Paper after-fee EV at checked limit':pct(preflight.paper_ev),
    };
    section.append(pairs(result.filled_quantity ? ev : {
      'Sizing basis':'$25 net win',
      ...ev,
      'Checked Paper limit':(100*number(preflight.limit)).toFixed(3)+'¢',
      ...(preflight.quantity == null ? {} : {'Contracts available / required':preflight.depth+' / '+preflight.quantity}),
      ...(preflight.fee_bound == null ? {} : {'Paper fee bound':cash.format(number(preflight.fee_bound))}),
    }));
  }
  if (result.filled_quantity) {
    section.append(pairs({
      'Contracts filled':result.filled_quantity+' / '+result.native_quantity,
      'Average execution price':(100*Number(result.average_price)).toFixed(3)+'¢',
      'Amount spent including fees':cash.format(result.spent),
      'Fees':cash.format(result.actual_fee),
      'Net win if selection wins':cash.format(result.net_win_usd),
    }));
  }
  if (result.dispatched_at) section.append(pairs({'Dispatch claimed':dateTime(result.dispatched_at)}));
  if (result.attempts?.length) section.append(candidateChecks(result.attempts));
  const path='/api/research/workspace/campaigns/'+encodeURIComponent(campaignId)+
    '/novig-paper/'+encodeURIComponent(result.ticket_id);
  const links=node('div',undefined,'workspace-links');
  links.append(link('Paper order evidence',path),link('Export Paper evidence',path+'?export=1'));
  section.append(links);
  return section;
}
