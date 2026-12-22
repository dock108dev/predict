import {count,label,link,node,pairs,pct,readJSON,table,time,usd} from './workspace-ui.js';
import {number,odds,selection,venue} from './workspace-format.js';

const path='/api/research/workspace/novig-week/report';
const names={win_25:'Win $25',win_5:'Win $5',post_only:'Post-only'};
const referenceLabels={coverage_gap:'Coverage gap',line_mismatch:'Line mismatch',paired:'Paired',
  pending:'Awaiting capture',not_sampled:'Not sampled',sportsbook_capture_late:'Capture late'};
const unavailable=value=>value==null ? 'Unavailable' : usd(value);

function section(parent,title) {
  const block=node('section',undefined,'experiment-section');
  parent.append(block);
  block.append(node('h3',title));
  return block;
}

function comparisonRows(root,drift) {
  const showPrice=(price,family)=>selection({side:price.side,family,line:price.line})+' '+odds(price.price_american);
  const rows=drift.comparisons.map(row=>{
    const title=node('div');
    const query=new URLSearchParams({campaign:row.campaign_id,view:'ledger',trade:row.ticket_id});
    const lastWord=row.selection?.split(/\s+/).at(-1);
    const hasLine=number(row.line)!=null && number(lastWord)===number(row.line);
    title.append(link(row.title || 'Saved decision','/experiments?'+query),
      node('small',hasLine ? row.selection :
        selection({selection_label:row.selection,side:row.side,family:row.family,line:row.line})),
      node('small','Decision observed '+time(row.observed_at)));
    const source=node('div',venue(row.book));
    if (row.prices) source.append(node('small',row.prices.map(price=>showPrice(price,row.family)).join(' · ')));
    if (row.direct_at) source.append(node('small',time(row.direct_at)));
    if (row.capture_ticket_id) source.append(link('Saved capture',
      '/api/research/workspace/campaigns/'+row.capture_campaign_id+'/price-audit/'+row.capture_ticket_id+'/screenshot'));
    const state=node('div',referenceLabels[row.reason] || referenceLabels[row.status] || label(row.status));
    if (row.reason && !referenceLabels[row.reason]) state.append(node('small',label(row.reason)));
    if (row.original_reason && row.original_reason!==row.reason) state.append(node('small','Saved coverage · '+label(row.original_reason)));
    if (row.reused_capture) state.append(node('small','Shared Win $25 capture'));
    return [title,names[row.variant],pct(row.original_ev),pct(row.direct_ev),source,state];
  });
  if (rows.length) {
    const preview=24;
    root.append(table(['Game and selection','Variant','Saved EV','Direct EV','Source','Coverage'],rows.slice(0,preview)));
    if (rows.length>preview) root.append(node('p',`Showing ${preview} of ${count(rows.length)} comparisons. The export includes every saved comparison.`));
  } else root.append(node('p','No direct reference comparisons are retained yet.'));
}

function paint(body,report) {
  const {window,variants,drift,signed_paper:signed}=report;
  const variantRows=Object.keys(names).map(key=>[key,variants[key]]);
  body.append(pairs({
    'Scheduled interval':time(window.activation_at)+' to '+time(window.expires_at),
    'Scheduled duration':count(window.scheduled_hours)+' hours',
    'Decisions through':time(window.observed_through),
    'Retained or announced games':count(window.scheduled_games),
    'Games with an observation':count(window.observed_games),
    'Games with closed windows':count(window.complete_window_games),
    'Games with decisions in all variants':count(window.decision_complete_games),
    'Games in open windows':count(window.open_window_games),
    'Games with upcoming windows':count(window.upcoming_window_games),
  }));
  const activity=section(body,'Activity and coverage');
  activity.append(table(['Variant','Modeled trades','Modeled trades / 24 h','Traded games','Screened / due games','Zero opportunities',
    'Stale','Unavailable or absent','Missed with proof','Target-size exclusions'],
    variantRows.map(([key,row])=>{
      const {coverage:c,financial:f}=row;
      const screened=(c.qualified || 0)+(c.screened_zero || 0);
      const unavailableCount=(c.read_failed || 0)+(c.source_incomplete || 0)+(c.absent || 0)+(c.authority_unverified || 0);
      return [names[key],count(f.recorded_trades),row.trades_per_24_hours==null ? 'Unavailable' : row.trades_per_24_hours.toFixed(2),
        count(f.traded_games),count(screened)+' / '+count(row.coverage_denominator),count(c.screened_zero || 0),
        count(c.stale || 0),count(unavailableCount),count(row.missed_games.length),
        count(row.assessment.confirmed_target_size_shortages || 0)];
    })));
  activity.append(node('p','Coverage counts each game once per variant when its window becomes due. Missing and stale inputs cannot establish a zero-opportunity game.'));
  for (const [key,row] of variantRows) {
    const detail=node('details');
    detail.append(node('summary',names[key]+' activity detail'),pairs({
      'Recorded pass reasons':Object.entries(row.pass_reasons).map(([reason,total])=>label(reason)+' '+count(total)).join(' · ') || 'None',
      'Trade counts by Eastern date':Object.entries(row.trades_by_eastern_date).map(([date,total])=>date+' '+count(total)).join(' · ') || 'None',
      'Matched offers at latest assessments':count(row.assessment.matched_offers_at_latest_assessment || 0),
      'Qualified offers at latest assessments':count(row.assessment.qualified_offers_at_latest_assessment || 0),
      'All size-related exclusions':count(row.assessment_reasons.insufficient_size || 0),
      'Source evidence incomplete':count(row.coverage.source_incomplete || 0),
      'Quote authority unverified':count(row.coverage.authority_unverified || 0),
      'Failed reads':count(row.coverage.read_failed || 0),
      'Absent observations':count(row.coverage.absent || 0),
      'Excluded games':count(row.coverage.excluded || 0),
    }));
    activity.append(detail);
  }
  if (signed) section(body,'Signed Novig Paper orders').append(pairs({
    'Win $25 handoffs':count(signed.handoffs),
    'Waiting for a check':count(signed.waiting),
    'Skipped before submission':count(signed.skipped),
    'Confirmed submissions':count(signed.sent),
    'Orders filled':count(signed.filled),
    'Orders awaiting reconciliation':count(signed.reconciliation_pending),
  }));
  const performance=section(body,'Modeled paper performance');
  performance.append(table(['Variant','Modeled commitment','Priced and graded','Pending grades','Other unpriced grades',
    'Graded commitment','Expected P&L','Modeled P&L'],variantRows.filter(([,row])=>!row.post_only)
      .map(([key,{financial:f}])=>[names[key],unavailable(f.committed_usd),count(f.comparable_trades),
        count(f.pending_trades),count(f.recorded_trades-f.comparable_trades-f.pending_trades),
        unavailable(f.comparable_stake_usd),unavailable(f.expected_pnl_usd),unavailable(f.actual_pnl_usd)])));
  performance.append(node('p','Expected and modeled P&L use the same priced tickets with matching retained grades.'));
  performance.append(pairs({
    'Occurrences screened by all three variants':count(report.comparable_occurrences),
    'Win $25 trades in those occurrences':count(variants.win_25.common_screened.trades),
    'Win $5 trades in those occurrences':count(variants.win_5.common_screened.trades),
    'Post-only intents in those occurrences':count(variants.post_only.common_screened.intents),
    'Same-contract taker occurrences':count(report.exact_taker_occurrences),
    'Same-contract occurrences graded for both takers':count(report.exact_taker_graded_occurrences),
  }));
  if (report.exact_taker_graded_occurrences) {
    performance.append(table(['Variant','Paired commitment','Expected P&L','Modeled P&L'],
      variantRows.filter(([,row])=>row.exact_taker_comparison).map(([key,{exact_taker_comparison:f}])=>
        [names[key],unavailable(f.comparable_stake_usd),unavailable(f.expected_pnl_usd),unavailable(f.actual_pnl_usd)])));
  }
  const post=variants.post_only.post_only;
  const states=values=>Object.entries(values).map(([state,total])=>label(state)+' '+count(total)).join(' · ') || 'No intents';
  performance.append(pairs({
    'Post-only intents':count(post.intents),'Proposed commitment':unavailable(post.intended_cash_usd),
    'Fill evidence':states(post.fill_states),'Queue position':states(post.queue_states),
  }));
  const execution=section(body,'Novig ask at simulated submission');
  execution.append(pairs({
    'Exact ask held':count(drift.execution.ask_held || 0),
    'Ask repriced':count(drift.execution.repriced || 0),
    'Displayed size decreased':count(drift.execution.lost_size || 0),
    'Recomputed EV at or below the minimum':count(drift.execution.below_minimum || 0),
    'Recheck unavailable':count(drift.execution.unavailable || 0),
    'Recheck pending':count(drift.execution.pending || 0),
    'Decision audit missing':count(drift.execution.audit_missing || 0),
  }));
  const reference=section(body,'Direct sportsbook reference');
  reference.append(pairs({
    'Unique retained direct captures':count(drift.reference.unique_direct_captures),
    'Priced variant comparisons':count(drift.reference.exact_variant_comparisons || 0),
    'Reference pair repriced':count(drift.reference.reference_prices_changed || 0),
    'Reference pair prices held':count(drift.reference.reference_prices_held || 0),
    'Direct EV at or below the minimum':count(drift.reference.direct_below_minimum || 0),
    'Late observations':count(drift.reference.late_observations || 0),
    'Coverage gaps':count(drift.reference.coverage_gap || 0),
    'Direct line mismatches':count(drift.reference.line_mismatch || 0),
    'Direct capture pending':count(drift.reference.pending || 0),
    'Intentionally unsampled':count(drift.reference.not_sampled || 0),
    'BetMGM New Jersey direct coverage':drift.reference.betmgm_paired_records ?
      count(drift.reference.betmgm_paired_records)+' paired variant records' : 'Unavailable',
    'BetMGM gap on selected occurrences':count(drift.reference.betmgm_occurrences_affected),
    'BetMGM gap on variant records':count(drift.reference.betmgm_selected_records_affected || 0),
  }));
  comparisonRows(reference,drift);
}

export async function showNovigReport(root,campaign,onUnavailable) {
  root.classList.add('novig-week-report');
  const heading=node('h2','Week report');
  heading.id='novig-week-report';
  const status=node('p','Reading retained decisions…');
  status.setAttribute('role','status');
  const body=node('div');
  root.append(heading,status,body);
  try {
    const report=await readJSON(path+'?'+new URLSearchParams({campaign}));
    if (!root.isConnected) return;
    if (report.state==='archived') return onUnavailable(true);
    status.textContent={week_to_date:'Week to date',final:'Decision window ended',stopped:'Decision window stopped',
      unconfigured:'Waiting for activation'}[report.state] || 'Report unavailable';
    if (report.state==='unconfigured') return;
    body.append(link('Export report and original inputs',path+'?'+new URLSearchParams({campaign,export:'1'}),'research-button'));
    paint(body,report);
  } catch(error) {
    if (error.status===404 && root.isConnected) return onUnavailable();
    status.textContent=error.message;
  }
}
