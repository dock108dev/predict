// Keep sampled observations separate from frozen, independently checked choices.
import {count,link,money,node,pct,readJSON,stack,table} from './workspace-ui.js';
import {fairOdds,number,selection} from './workspace-format.js';
import {markets as marketPolicy,reviewing} from './paper-review.js';
import {closingDetail} from './sportsbook-close.js';

export const mainPolicy='main-first-v1';
export const mainRules=[
  'Paper simulation only on Kalshi and Polymarket US. Observe the final 24 hours of scheduled games. Full-game moneylines, spreads and totals can qualify.',
  'Mains open 60 minutes before start. Alternates open 30 minutes before start. All purchases close with 5 minutes left. A qualifying main can win immediately.',
  'Risk up to $10 including fees. Require enough depth for the largest legal quantity, effective odds from −300 through +300 before rounding and at least 3.00% after-fee EV. EV divides expected profit by actual risk and rounds half up to two percentage decimals.',
  'Use the lowest fair win probability from at least two complete sportsbook pairs on the exact line. Use the selected book’s main line. Both fresh price checks must pass within five seconds. A separate execution book must still support the full purchase at the original price or better within five more seconds.',
  'Take the highest verified EV among mains. Otherwise prefer the nearest alternate to the main in each market, then higher EV. Across markets choose fair probability closest to 50%, then higher EV and a stable offer ID.',
  'One purchase per game across all exchanges. No re-entry, opposing trades or additional daily or open-risk caps. After a resolved failure, wait 10 seconds for a changed opportunity. Unresolved attempts block another purchase.',
  'Check up to 4 groups per game and up to 16 contenders together. Checks spend sportsbook credits under existing limits. Pauses, incomplete comparisons and storage pressure can prevent a purchase. Stop ends new requests for this run. Storage limits apply across restarts. Ordinary scores can still settle or correct a grade.',
  'The Dashboard defaults to offers from $1 at the ask. Its calculation size is separate. Sampled trends never affect selection. Visible depth cannot guarantee a fill or a payout.'
];

const note=text=>node('p',text,'experiment-note');
const quantity=(n,label)=>count(n)+' '+label+(n===1?'':'s');
const odds=value=>fairOdds(value)??'Unavailable';
const point=value=>number(value)==null?'Unavailable':String(number(value));
const definition=key=>({'eligible-roles-v2':'Eligible lines v2',legacy:'Earlier rules','comparison-only':'Comparison only'})[key]||key;
const phases={early:'24h to 60 min',main:'60 to 30 min',both:'30 to 5 min',closing:'Final 5 min'};
const reasons={
  highest_main_ev:'Highest verified EV among mains',
  nearest_then_even:'Nearest alternate in each market, then fair probability closest to 50%',
  comparison_incomplete:'An unresolved comparison prevented a purchase',
  no_verified_choice:'No contender qualified for selection',
  effective_odds_out_of_range:'After-fee odds outside the configured range',
  insufficient_displayed_size:'Too little depth for the full risk model',
  classification_changed:'Main line or role changed during verification',
  main_anchor_missing:'No verified sportsbook main line',
  main_anchor_conflict:'Conflicting sportsbook main lines',
  alternate_not_open:'Alternate window had not opened',
  main_not_open:'Main window had not opened',
  purchase_closed:'Purchases closed',
  decision_capacity:'Required decision evidence exceeded capacity',
  measurement_missing:'Optional measurements unavailable',
  attempt_capacity:'Game comparison limit reached',
  already_filled:'A purchase already filled in this game',
  comparison_pending:'Another comparison or execution was still pending',
  comparison_cooldown:'Within ten seconds of a failed attempt',
  comparison_unchanged:'No new terms since previous comparisons',
  comparison_capacity:'Too many candidates to verify as one group',
};
export const mainLabel=(key,title)=>reasons[key]||title(key);

function metric(label,value) {
  const cell=node('span',undefined,'study-metric');
  cell.append(node('small',label),node('strong',value));
  return cell;
}

export function comparison(decision,{title,when},delays={}) {
  const body=node('div',undefined,'main-comparison');
  body.append(node('strong',mainLabel(decision.reason,title)),note('Decision cutoff · '+when(decision.cutoff)));
  if (decision.unchanged_failures?.length) {
    body.append(note('Unchanged from prior failures, skipped · #'+decision.unchanged_failures.join(', #')));
  }
  if (!decision.candidates) return body;
  body.append(note(quantity(decision.candidates.length,'contender')+' · '+
    count(decision.candidates.filter(c=>c.reason===null).length)+' qualified'));
  for (const c of decision.candidates) {
    const selected=c.id===decision.winner;
    const role=title(c.role)+(c.anchor==null||c.role==='main'?'':' · Main '+point(c.anchor)+' · Distance '+point(c.distance));
    const item=node('div',undefined,'main-contender');
    const reason=c.reason==='sportsbook_late'?delays[c.observation_id]||c.reason:c.reason;
    const outcome=selected?'Selected':reason===undefined?'Verdict unavailable':reason?mainLabel(reason,title):
      c.role==='alternate'&&decision.reason==='highest_main_ev'?'Verified · Main takes priority':'Verified';
    item.append(stack('#'+c.observation_id+' · '+title(c.venue)+' · '+title(c.family)+' · '+selection(c),
      role+' · '+outcome),metric('After fees',c.effective_odds??'Unavailable'),metric('Fair',odds(c.probability)),
      metric('Net EV',pct(c.ev)),metric('Risk',money(c.risk)),metric('Expected',money(c.expected)));
    body.append(item);
  }
  body.append(note('Verified terms before execution. Spread anchors use the home side. Each quote keeps its original side.'));
  return body;
}

function screening(games,decisions,{samplesOnly=false}={}) {
  const phases=games.flatMap(game=>[game.windows.main,game.windows.both]).filter(Boolean);
  const windows=phases.filter(w=>w.screening);
  const prior=phases.flatMap(w=>w.earlier_screening?[w.earlier_screening]:[]);
  const total=(rows,key)=>rows.length&&rows.every(row=>row[key]!=null)
    ?rows.reduce((sum,row)=>sum+row[key],0):null;
  const coverage=(label,rows)=>{
    const columns=[[label,'seen'],['Exchange stale','stale'],['Evaluated','evaluated'],['Skipped','skipped']];
    if (total(rows,'rejected')!==0) columns.push(['Rejected','rejected']);
    columns.push([samplesOnly?'Passed sample screen':'Qualified','qualified']);
    return table(columns.map(([name])=>name),[columns.map(([,key])=>count(total(rows,key)))]);
  };
  const current=windows.map(w=>w.screening);
  const sum=key=>total(current,key);
  const body=node('div',undefined,'study-history');
  const seen=sum('seen'),evaluated=sum('evaluated'),qualified=sum('qualified');
  body.append(node('h4',samplesOnly?'Purchase-window samples':'Purchase window coverage'));
  if (samplesOnly) body.append(note('Each reading describes one line at one sample time. The same offer can appear repeatedly. Missing samples leave conditions unknown.'));
  if (sum('skipped')||total(prior,'skipped')) body.append(note('Skipped readings fell below 3% EV, had after-fee odds outside −300 to +300 or lacked depth for the full $10 model.'));
  if (prior.length) {
    body.append(note('Earlier readings included alternates before they could be bought. These totals are separate.'),
      coverage('Earlier readings',prior));
    if (windows.length) body.append(note('Window-specific counts since '+
      new Date(Math.min(...windows.map(w=>Date.parse(w.screening.since)))).toLocaleString()+'.'));
  }
  if (seen==null && !prior.length) body.append(note('No screening totals available for the purchase windows yet.'));
  if (seen!=null) {
    const missing=seen-evaluated;
    body.append(coverage('Readings',current));
    body.append(note(count(missing)+' eligible readings lacked usable evidence. '+count(sum('stale'))+
      ' had expired exchange books, '+count(sum('reference'))+' lacked sportsbook evidence and '+
      count(missing-sum('stale')-sum('reference'))+' had other gaps. Repeated readings can describe the same offer.'));
    if (sum('waiting')||sum('unclassified')) body.append(note('Outside eligible readings · '+
      count(sum('waiting'))+' alternates waiting to open · '+count(sum('unclassified'))+' with unknown line type.'));
    if (sum('unclassified')) {
      const causes=windows.flatMap(w=>Object.entries(w.screening.unclassified_reasons||{}));
      const total=accept=>causes.reduce((n,[k,v])=>n+(accept(k)?v:0),0);
      const missingPair=total(k=>k==='reference_exact_pair_unavailable');
      const references=total(k=>k.startsWith('reference_'));
      if (references) body.append(note('Of the unknown line types, '+count(references)+
        ' lacked sportsbook evidence, including '+count(missingPair)+' without an exact pair.'));
      if (total(()=>true)<sum('unclassified')||total(k=>k==='other'))
        body.append(note('Some unknown line types have no retained cause.'));
    }
    const unavailable=['inactive','stream_interrupted','occurrence_changed'].map(k=>windows.reduce((n,w)=>n+(w.screening[k]||0),0));
    if (unavailable.some(Boolean)) body.append(note(count(unavailable[0])+' inactive · '+count(unavailable[1])+
      ' interrupted · '+count(unavailable[2])+' changed game identity.'));
    if (!samplesOnly&&qualified===0&&(missing>0||windows.some(w=>w.gaps))) body.append(note('No observed qualifier. Gaps leave other opportunities unknown.'));
  }
  if (samplesOnly) return body;
  const compared=decisions.reduce((n,d)=>n+d.contenders,0);
  body.append(note('Contenders '+count(compared)+' · Comparison groups '+count(decisions.length)+
    ' · Paper purchases '+count(decisions.filter(d=>d.status==='filled').length)+'. '+
    'Only qualifying offers enter independent checks. Unchanged offers can appear in several samples.'));
  return body;
}

function priorWindows(game) {
  return Object.entries(game.source_history||{}).flatMap(([source,windows])=>
    Object.entries(windows).map(([phase,w])=>[source.split(':')[1],phase,w]));
}

function samples(games) {
  const panel=node('details');
  panel.append(node('summary','Collection diagnostics · Optional samples'),screening(games,[],{samplesOnly:true}));
  return panel;
}

// Send, receipt and final verdict have separate clocks. Never substitute a claim.
export function verification(row,{title,when,inspect}) {
  const panel=node('div',undefined,'leg-evidence');
  const legs=node('div',undefined,'check-legs');
  const leg=(label,sent,reply,status,reason,timely)=>{
    const cell=node('section');
    cell.append(node('strong',label),node('span',mainLabel(reason||status,title)+(timely===false?' · Late':'')),
      node('small',sent?'Sent '+when(sent):'No dispatch recorded'),
      node('small',reply?'Reply '+when(reply):'No reply recorded'));
    legs.append(cell);
    return cell;
  };
  leg(title(row.venue),row.exchange_sent_at||row.sent_at,row.exchange_response_at,
    row.exchange_disposition,row.exchange_reason,row.exchange_timely);
  const sports=leg('SportsGameOdds',row.sportsbook_requested_at,row.sportsbook_received_at,
    row.sportsbook_status,row.sportsbook_delay||row.sportsbook_reason,row.sportsbook_timely);
  if (row.sportsbook_request_id) sports.append(node('small','Request '+row.sportsbook_request_id+' · '+
    quantity(row.sportsbook_credits,'credit')+' · Count shared IDs once'));
  panel.append(legs,node('strong','Combined · '+mainLabel(row.reason||row.disposition,title)+' · '+when(row.persisted_at)));
  if (row.verification_cause==='stale') panel.append(note(row.exchange_reason==='stale'?
    'Independent exchange evidence was stale at verification.':
    'Exchange evidence expired by the combined verdict. The original response is shown above.'));
  if (inspect) {
    const button=node('button','Inspect #'+row.id);
    button.onclick=()=>inspect(button,row);
    panel.append(button);
  }
  return panel;
}

async function gameEvidence(data,game,decisions,scope,{api,signal}) {
  const run=data.run.id;
  const read=params=>readJSON(api+'?'+new URLSearchParams({run,...params}),
    {signal:AbortSignal.any([signal,AbortSignal.timeout(15000)])});
  const rows=[],revisions=[];
  if (scope) {
    const {cut}=data.market_opportunities;
    let intervals=data.market_opportunities.rows.filter(item=>item.game===game.game);
    if (intervals.length!==scope.opportunities) {
      const result=await read({opportunities:1,game:game.game,cut});
      if (result.cut_changed||result.market_opportunities?.cut!==cut) throw Error('changed');
      intervals=result.market_opportunities.rows;
    }
    for (const item of intervals) {
      for (const revision of item.revisions) {
        revisions.push({item,revision});
        rows.push(...revision.attempts);
      }
    }
    return {rows,revisions,partial:intervals.length<scope.opportunities};
  }
  // Reuse the current page when possible. Each frozen Main-first episode has
  // at most 16 members, so a single ledger page suffices for a missing group.
  for (const d of decisions) {
    const members=report=>report.rows.filter(r=>r.episode===d.episode&&r.canonical_game_id===game.game);
    let group=members(data);
    if (group.length!==d.contenders) {
      const result=await read({search:d.episode,through:data.through});
      const latest=result.paper.decisions.find(item=>item.episode===d.episode);
      if (JSON.stringify(latest)!==JSON.stringify(d)) throw Error('changed');
      group=members(result);
    }
    rows.push(...group);
  }
  return {rows,revisions,partial:rows.length!==decisions.reduce((n,d)=>n+d.contenders,0)};
}

function trail(data,game,decisions,scope,tools) {
  const {when,title,url}=tools;
  const list=node('ol',undefined,'game-trail');
  const events=[];
  const add=(at,label,...content)=>{
    const event=node('li');
    event.append(node('small',when(at)),node('strong',label),...content);
    events.push({at:at?Date.parse(at):Infinity,event});
  };
  const render=()=>{
    events.sort((a,b)=>a.at-b.at);
    list.replaceChildren(...events.map(e=>e.event));
  };
  if (game.samples) add(game.first_at,'First retained observation',note(quantity(game.samples,'sample')+' · Last '+when(game.last_at)));
  for (const d of decisions) {
    const group=link('Inspect contenders',url({run:data.run.id,panel:'observations',search:d.episode,through:data.through}),'research-button');
    add(d.cutoff,quantity(d.contenders,'contender')+' entered comparison',group);
    if (!d.comparison) add(null,d.states.stopped?'Stopped before selection':'Decision unavailable');
    if (d.status==='filled') {
      const settled=['win','loss','push','void'].includes(d.grade);
      add(d.finished_at,'Purchased on '+title(d.venue)+' · '+(d.effective_odds??'Unavailable')+' after fees',
        note(money(d.risk)+' risk · '+money(d.expected)+' expected · '+(d.grade==='pending'?'Grade pending':title(d.grade))),
        link('Open trade #'+d.id,url({run:data.run.id,panel:settled?'settled':'active',search:d.episode,through:data.through}),'research-button'),
        closingDetail(data.closing?.trades[d.id]));
    } else if (d.status&&d.comparison?.winner) add(d.finished_at,'Execution · '+title(d.status)+' · '+mainLabel(d.reason,title));
  }
  if (!decisions.length) add(null,'No comparison recorded',note(supportingFact(game,decisions,scope,tools,marketPolicy(data.settings))));
  render();
  const load=async()=>{
    const status=node('li','Reading recorded checks…');
    list.append(status);
    try {
      const {rows,revisions,partial}=await gameEvidence(data,game,decisions,scope,tools);
      for (const {item,revision:r} of revisions) {
        const target={run:data.run.id,panel:'positive',search:item.opportunity_id,cut:data.market_opportunities.cut};
        add(r.observed_at,title(item.venue)+' · '+selection(item)+' · '+pct(r.markets.ev)+' Markets EV',
          link('Revision #'+r.id,url(target)),note((r.purchase_range?'In purchase range':'Outside purchase range')+
            (r.attempts.length?'':' · No check recorded · '+mainLabel(r.status,title))));
      }
      for (const row of rows) {
        add(row.detected_at,'Check #'+row.id+' · '+title(row.venue)+' · '+selection(row),verification(row,tools));
        if (row.main_decision) {
          // A cutoff describes the inputs, not when the choice was made.
          add(row.main_decision.cutoff,'Comparison cutoff',
            comparison(row.main_decision,tools,{[row.id]:row.sportsbook_delay}));
          if (row.main_decision.winner) add(row.execution_requested_at,'Execution book · '+title(row.venue),
            note((row.execution_requested_at?'Reply '+when(row.execution_received_at):'No dispatch recorded')+
              ' · '+title(row.execution_reason||row.execution_cause||row.paper_reason||row.paper_status)));
        }
        for (const {id,grade,recorded_at} of row.grades||[])
          add(recorded_at,'Recorded grade #'+id+' · '+title(grade.state),note(money(grade.pnl_usd)));
        if (row.grade_state&&row.grade_state!=='pending') add(row.grade_observed_at,'Current result · '+title(row.grade_state),
          note('Realized '+money(row.grade_pnl_usd)+(row.grades?.length?'':' · Earlier grade versions unavailable here. Inspect the trade for prior score evidence.')));
      }
      if (partial) add(null,'Partial history · Open Checks for the remaining records.');
      render();
    } catch (error) {
      const retry=node('button','Retry checks');
      retry.onclick=()=>{status.remove();void load();};
      status.replaceChildren(note(error.message==='changed'?'Evidence changed. Refresh the run.':'Could not load the remaining checks.'),retry);
    }
  };
  if (decisions.length||scope) void load();
  return list;
}

function history(data,game,decisions,tools,scope) {
  const {url,when}=tools;
  const body=node('div',undefined,'study-history');
  const time=mins=>game.kickoff?when(new Date(Date.parse(game.kickoff)-mins*60000)):'Unavailable';
  const settings=data.settings;
  body.append(reviewing(settings)?note('Each revision uses its recorded trigger version. Open the opportunity to check its window.'):note('Main opens '+time(settings.main_minutes)+' · Alternates '+time(settings.alternate_minutes)+' · Purchases close '+time(settings.stop_minutes)),
    trail(data,game,decisions,scope,tools));
  if (marketPolicy(settings)) {
    if (scope) body.append(note(count(scope.covered)+' of '+count(scope.opportunities)+(scope.opportunities===1?' opportunity':' opportunities')+' received both requests. '+
      count(scope.range_covered)+' of '+count(scope.purchase_range)+' received both in purchase range.'),
      link('Inspect opportunities and both requests',url({run:data.run.id,panel:'positive',game:game.game,cut:data.market_opportunities.cut}),'research-button'));
    const panel=samples([game]);
    body.append(panel);
    if (game.samples) panel.append(sampleHistory(data,game,tools));
    return body;
  }
  const panel=node('details');
  panel.append(node('summary','Sample history and exclusions'),screening([game],decisions),sampleHistory(data,game,tools));
  body.append(panel);
  return body;
}

function sampleHistory(data,game,{api,when,title}) {
  const body=node('div',undefined,'study-history');
  for (const [version,peak] of Object.entries(game.peaks)) {
    if (marketPolicy(data.settings)) continue;
    const label=peak.max_qualifying==null?'Unknown':(peak.gaps?'At least ':'')+count(peak.max_qualifying);
    body.append(note(definition(version)+' · Peak choices '+label+' · '+count(peak.attempts)+' comparison groups.'));
  }
  const earlier=Object.values(game.windows).filter(w=>w.earlier_window);
  for (const {earlier_window:w} of earlier) body.append(note('Earlier interval through '+when(w.last_at)+
    ' · '+count(w.samples)+' samples · '+count(w.omitted)+' line readings without retained detail.'));
  body.append(node('h4','Observed windows'),note('Last sample '+when(game.last_at)+'. A missing window can be pending or unavailable. Counts describe samples only.'));
  body.append(table(['Before start','Covered / sampled','Gaps','Peak choices','First qualifying','Last qualifying'],
    Object.entries(phases).map(([key,name])=>{
      const w=game.windows[key];
      return w?[w.measurement_version?name+' · '+definition(w.measurement_version):name,w.covered_samples+' / '+w.samples,w.gaps,
        w.gaps?(w.max_qualifying?'At least '+count(w.max_qualifying):'Unknown'):w.max_qualifying??'Unknown',when(w.first_qualified_at),when(w.last_qualified_at)]:
        [name,'No samples','—','—','—','—'];
    })));
  const prior=priorWindows(game);
  if (prior.length) body.append(node('h4','Exchange history before matching'),
    note('These records belong to this game. Their samples can overlap, so they are shown separately from the matched totals.'),
    table(['Exchange','Before start','Samples','Gaps','First sample','Last sample'],
      prior.map(([venue,phase,w])=>[title(venue),phases[phase],count(w.samples),count(w.gaps),when(w.first_at),when(w.last_at)])));
  const skipReasons=new Set(data.measurements.skip_reasons);
  const purchase=[game.windows.main,game.windows.both].filter(Boolean);
  const occurrences=(windows,reason)=>windows.some(w=>w.reasons.other&&w.reasons[reason]==null)
    ?'Unknown':count(windows.reduce((n,w)=>n+(w.reasons[reason]||0),0));
  const skipped=[],exclusions=[];
  for (const [reason,n] of Object.entries(game.reasons)) {
    if (skipReasons.has(reason)) {
      const label=({edge_below_threshold:'EV below 3%',effective_odds_out_of_range:'After-fee odds outside −300 to +300',
        insufficient_displayed_size:'Too little depth for the full $10 model'})[reason]||mainLabel(reason,title);
      skipped.push([label,purchase.length?occurrences(purchase,reason):'—',
        occurrences(Object.values(game.windows),reason)]);
    } else exclusions.push([mainLabel(reason,title),count(n)]);
  }
  if (skipped.length) body.append(table(['Skipped','Purchase windows','All windows'],skipped));
  if (exclusions.length) body.append(table(['Recorded exclusions and gaps','Occurrences'],exclusions));
  const more=node('button','Show sampled lines');
  const read=async()=>{
    more.disabled=true;
    more.textContent='Reading measurements…';
    try {
      const current=await readJSON(api+'?'+new URLSearchParams({run:data.run.id,measured_game:game.game}),
        {signal:AbortSignal.timeout(15000)});
      const lines=[];
      const windows=[...Object.entries(current.windows).map(([key,w])=>[phases[key],w]),
        ...priorWindows(current).map(([,key,w])=>[phases[key]+' · Before matching',w])];
      for (const [label,window] of windows) {
        for (const line of window.lines) {
          const {open,last}=line;
          const outcome=last.reason?mainLabel(last.reason,title):'Qualified';
          const range=line.ranges.ev?.map(pct).join(' to ')??'Unavailable';
          lines.push([stack(selection(line),title(line.venue)+' · '+label),odds(open.price)+' → '+odds(last.price),
            odds(open.probability)+' → '+odds(last.probability),point(open.anchor)+' → '+point(last.anchor),
            range,money(last.liquidity),last.age==null?'Unavailable':last.age+' s',
            stack(count(line.episodes),line.observed_seconds+' s'),skipReasons.has(last.reason)?stack('Skipped',outcome):outcome]);
        }
      }
      more.replaceWith(note('First → last sample · Read through '+when(current.last_at)+'. Runs are qualifying episodes. Durations count adjacent qualifying samples with unchanged revisions only. Missing intervals are unknown.'),
        table(['Offer','Ask','Fair','Main','EV range','Last at ask','Quote age','Runs / time','Last state'],lines),
        note('Omitted line samples · '+count(windows.reduce((s,[,w])=>s+w.omitted,0))));
    } catch {
      more.disabled=false;
      more.textContent='Retry sampled lines';
    }
  };
  more.onclick=read;
  if (game.samples) body.append(more);
  return body;
}

function minutesLeft(data,game) {
  if (!game.kickoff) return null;
  return (Date.parse(game.kickoff)-Date.parse(data.run.stopped_at||data.as_of))/60000;
}

function state(data,game,decisions) {
  const minutes=minutesLeft(data,game);
  if (decisions.some(d=>d.status==='filled')) return 'Purchased';
  if (data.run.stopped_at) return 'Stopped';
  if (decisions.some(d=>!d.comparison||['waiting','checking','pending'].includes(d.status))) return 'Awaiting decision';
  if (minutes==null) return 'Time unavailable';
  if (reviewing(data.settings)) return minutes<=0?'Closed':'Observing';
  if (minutes<=data.settings.stop_minutes) return 'Closed';
  if (minutes>data.settings.main_minutes&&!decisions.length) return 'Observing';
  return minutes>data.settings.alternate_minutes?'Mains open':'Both windows open';
}

// The historical peak population also includes comparisons whose optional sample was shed.
function sampled(game) {
  return [game.windows,...Object.values(game.source_history||{})].some(w=>w?.main||w?.both);
}

function preference(decisions) {
  const complete=decisions.filter(d=>d.comparison);
  if (!complete.length) return 'No completed comparisons yet.';
  let mixed=0,preferred=0,filled=0,unknown=0;
  for (const {comparison:c,contenders,status} of complete) {
    const verified=c.candidates?.filter(row=>row.reason===null);
    if (!verified||c.candidates.length!==contenders||
      c.candidates.some(row=>row.reason===undefined||(!row.reason&&!['main','alternate'].includes(row.role)))) {
      unknown++;
      continue;
    }
    if (!verified.some(row=>row.role==='main')||!verified.some(row=>row.role==='alternate')) continue;
    mixed++;
    if (verified.some(row=>row.id===c.winner&&row.role==='main')) {
      preferred++;
      if (status==='filled') filled++;
    }
  }
  if (unknown===complete.length) return 'Main vs alternate unavailable · Candidate evidence missing.';
  return (unknown?'At least ':'')+mixed+' of '+complete.length+(complete.length===1?' decision':' decisions')+' had both a verified main and alternate. '+
    (mixed?preferred+(preferred===1?' main selected · ':' mains selected · ')+filled+' filled.':unknown?'':'No mixed comparison.')+
    (unknown?' Evidence incomplete for '+unknown+'.':'');
}

function supportingFact(game,decisions,scope,{title},markets) {
  const d=decisions.find(d=>d.status==='filled')||decisions[0];
  if (d) {
    const choice=d.comparison?.candidates?.find(c=>c.id===d.comparison.winner);
    if (d.status==='filled') return title(d.venue)+' · '+(choice?selection(choice)+' · ':'')+money(d.risk)+' risk';
    if (!d.comparison) return d.states.stopped?'Stopped before selection':count(d.verified)+' of '+count(d.contenders)+' verified';
    if (d.comparison.winner) {
      if (d.status==='unfilled') return 'Execution failed · '+mainLabel(d.reason,title);
      return 'Selected · '+(d.reason?mainLabel(d.reason,title):'Awaiting execution');
    }
    return mainLabel(d.comparison.reason,title);
  }
  if (scope) return scope.range_covered<scope.purchase_range?
    count(scope.purchase_range-scope.range_covered)+' missing purchase-range checks':count(scope.opportunities)+' positive · No comparison';
  if (markets) return 'No recorded comparison';
  if (!sampled(game)) return 'No purchase-window sample';
  if (game.peak_incomplete||game.max_qualifying==null) return 'No comparison · Sample gaps';
  return game.max_qualifying?'Qualified in samples · No comparison':'No qualifying sample';
}

export function gameDecisions(data,tools) {
  const {when,url}=tools;
  const m=data.measurements;
  const markets=marketPolicy(data.settings);
  const ledger=data.market_opportunities;
  const scopes=new Map((ledger?.splits||[]).filter(s=>s.dimension==='game').map(s=>[s.key,s]));
  const games=new Map(m.games.map(g=>[g.game,g]));
  for (const [game,s] of scopes) if (!games.has(game)) games.set(game,{game,name:s.label,kickoff:s.kickoff,samples:0,windows:{}});
  const groups=new Map();
  const all=data.paper.decisions;
  for (const d of all) {
    if (!groups.has(d.game)) groups.set(d.game,[]);
    groups.get(d.game).push(d);
  }
  const metrics=node('div',undefined,'run-counts');
  const inWindow=m.games.filter(sampled).length;
  metrics.append(markets?metric('Opportunities',ledger?count(ledger.counts.opportunities):'Unavailable'):
    metric('In window / seen',m.observed?count(inWindow)+' / '+count(m.observed):'—'),
    metric('Contenders',count(all.reduce((n,d)=>n+d.contenders,0))),
    metric('Comparisons',count(all.length)),metric('Purchased',count(all.filter(d=>d.status==='filled').length)));
  const finding=node('div',undefined,'run-finding');
  if (markets&&ledger) {
    const c=ledger.counts;
    const gaps=c.purchase_range-c.range_covered;
    const target={run:data.run.id,panel:'positive',cut:ledger.cut};
    finding.append(node('strong',c.purchase_range?'Exchange and SportsGameOdds requests sent for '+count(c.range_covered)+' of '+count(c.purchase_range)+' in range.':
      c.opportunities?'No purchase-range opportunities recorded.':'No positive offers recorded.'),
      link(gaps?'Inspect purchase-range gaps':'Inspect opportunities',url(gaps?{...target,gap:'range'}:target)));
    if (all.length) finding.append(node('div',preference(all)));
  } else finding.append(node('strong',markets?'Opportunity coverage unavailable.':preference(all)));
  const priority=['Awaiting decision','Purchased','Both windows open','Mains open','Closed','Stopped','Time unavailable','Observing'];
  const records=Array.from(games.values(),game=>{
    const decisions=groups.get(game.game)||[];
    const scope=scopes.get(game.game);
    const outcome=state(data,game,decisions);
    return {game,decisions,scope,outcome};
  }).sort((a,b)=>priority.indexOf(a.outcome)-priority.indexOf(b.outcome)||
    (a.outcome==='Purchased'?Date.parse(b.decisions[0].finished_at)-Date.parse(a.decisions[0].finished_at):
      Date.parse(a.game.kickoff)-Date.parse(b.game.kickoff)));
  if (!records.length) return [finding,note('No games sampled yet. Missing coverage cannot establish zero opportunities.')];
  const observing=records.filter(r=>r.outcome==='Observing');
  const toolbar=node('div',undefined,'game-tools');
  const current=records.length-observing.length;
  const options=[['attention','In focus · '+current+' of '+records.length],['all','All games · '+records.length],
    ...priority.map(value=>[value,value+' · '+records.filter(r=>r.outcome===value).length]).filter(([,name])=>!name.endsWith('· 0'))];
  const filter=tools.choose('Show games',options,current?'attention':'Observing');
  toolbar.append(node('h3','Games'),filter.select);
  if (!markets) metrics.firstChild.title='Games sampled in purchase windows / observed games';
  const list=node('div',undefined,'study-picks game-list');
  const draw=()=>{
    const key=filter.select.value;
    const header=node('div',undefined,'game-head');
    for (const label of ['Game & start','Game status','Evidence']) header.append(node('span',label));
    list.replaceChildren(header);
    for (const {game,decisions,scope,outcome} of records) {
      if (key==='attention'?outcome==='Observing':key!=='all'&&key!==outcome) continue;
      const item=node('details',undefined,'study-pick');
      item.dataset.game=game.game;
      const summary=node('summary');
      const heading=node('span',undefined,'study-pick-name');
      heading.append(node('strong',game.name||game.game),node('small',when(game.kickoff)));
      const fact=outcome==='Observing'&&!reviewing(data.settings)?'Mains open '+when(new Date(Date.parse(game.kickoff)-data.settings.main_minutes*60000)):
        supportingFact(game,decisions,scope,tools,markets);
      summary.append(heading,node('strong',outcome),node('span',fact,'game-fact'));
      item.append(summary);
      item.ontoggle=()=>{
        if (item.open&&item.childElementCount===1) item.append(history(data,game,decisions,tools,scope));
      };
      list.append(item);
    }
    if (observing.length&&key==='attention') {
      const more=node('button','Browse observing games · '+observing.length);
      more.onclick=()=>{filter.select.value='Observing';draw();filter.select.focus();};
      list.append(more);
    }
  };
  filter.select.onchange=draw;
  draw();
  return [metrics,finding,toolbar,list,note('Full run · '+when(data.as_of)+(markets?'':' · In window counts games sampled during a purchase window.'))];
}

export function samplingReport(data,{block,when}) {
  const m=data.measurements, markets=marketPolicy(data.settings);
  const attempts=data.paper.decisions.filter(d=>d.comparison);
  const comparisons=attempts.filter(d=>d.verified>1);
  const populations=Object.entries(m.by_version);
  const parts=[note('Full run · '+when(data.as_of)+' · '+count(m.observed)+' games observed · '+count(m.games.filter(sampled).length)+' sampled in a purchase window.'),
    note('Original readings can repeat. An expired sample does not establish a failed check or a missed purchase. Discovery completeness requires an independent census.'),
    screening(m.games,data.paper.decisions,{samplesOnly:markets})];
  if (markets) return parts;
  parts.push(block('Simultaneous qualifying offers',
    table(['Definition','Sampled','None observed','One','Multiple','Unknown','Positive with gaps','Positive without comparison'],
      populations.map(([version,r])=>[definition(version),r.sampled,r.zero,r.one,r.multiple,r.unknown,r.incomplete_positive,count(r.without_comparison)])),
    note('Peak per game before independent checks. Unknown means incomplete evidence without an observed qualifier. Positive peaks with gaps are lower bounds. '+
      (populations.length>1?'Each game counts once per definition. Rows can overlap. ':'')+
      (m.by_version.legacy?'Earlier rules may include ineligible lines. ':'')+
      (m.by_version['comparison-only']?'Comparison-only groups lack a matching sampled interval. ':'')),
    note(!attempts.length?'No completed comparisons yet.':comparisons.length+' of '+quantity(attempts.length,'decision')+' had multiple verified candidates. '+preference(attempts))));
  return parts;
}

export function riskReport(data,{block,when,title}) {
  const {active_usd,peak_usd,peak_at}=data.exposure;
  const groups={role:'Selected line',timing:'Time left at purchase',odds:'After-fee odds',venue:'Exchange',day:'Fill day · ET'};
  const details=node('details');
  details.append(node('summary','All purchases by role, time, odds, venue and day'),
    note('Fills include open purchases. Only matching wins and losses contribute to the comparison.'),
    ...Object.entries(groups).flatMap(([key,label])=>{
      const rows=Object.entries(data.purchase_groups[key]).map(([name,s])=>[
        ['venue','role'].includes(key)?title(name):name,s.fills,s.compared,money(s.stake),money(s.expected),money(s.actual)]);
      return rows.length?[table([label,'Fills','Compared','Stake','Expected','Actual'],rows)]:[];
    }));
  return [block('Simulated exposure',node('strong',money(active_usd)+' open · '+money(peak_usd)+' peak'),
    note((peak_at?'Peak '+when(peak_at)+'. ':'')+'Risk runs from purchase until the latest retained grade time. Corrections can revise this reconstruction. Pending and unresolved trades remain open.'),details)];
}
