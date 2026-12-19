import {link,node,pairs,pct,readJSON,table,usd} from './workspace-ui.js';
import {novigMultiplier,number,venue} from './workspace-format.js';

const statusNames={
  pending:'Awaiting evidence', not_sampled:'Outside the sampled baseline',
  coverage_gap:'Coverage gap', observed:'Observed quote', simulated_fill:'Simulated fill',
  observed_quote:'Observed quote', qualifies:'Still qualifies', pass:'Pass',
  resting_intent:'Hypothetical resting intent', line_mismatch:'Line mismatch', paired:'Exact pair matched',
};
const differenceNames={
  price_movement:'Novig price moved', depth_loss:'Best-ask depth declined',
  fee_difference:'Modeled fee changed', reference_price_difference:'Sportsbook prices changed',
  line_mismatch:'Sportsbook line changed',
};
const reasonNames={
  ev_below_minimum:'Net EV fell to 3% or lower',
  sportsbook_capture_late:'Sportsbook capture was outside the pairing tolerance',
  sportsbook_schedule_mismatch:'Sportsbook kickoff is outside the schedule tolerance',
  sportsbook_capture_profile_unavailable:'No reviewed capture profile for this sportsbook market',
  sportsbook_firecrawl_rate_limited:'Firecrawl rate limit reached',
  sportsbook_firecrawl_timeout:'Sportsbook page did not render in time',
  pregame_window_closed:'Pregame window closed',
  occurrence_rescheduled:'Confirmed kickoff changed',
  fill_evidence_unknown:'Fill estimate unknown',
};

const savedText = value => value ?? 'Unavailable';
const statusLabel = value => statusNames[value] || savedText(value);
const reasonLabel = value => reasonNames[value] || value?.replaceAll('_',' ');
const price = value => {
  const payout=novigMultiplier(value);
  if (!payout) return 'Unavailable';
  const cents=(number(value)*100).toLocaleString('en-US',{maximumFractionDigits:5});
  return `${payout} (${cents}¢)`;
};
const amount = value => value == null ? 'Unavailable' : usd(value);
const marketLine = (value, family) => {
  const line=number(value);
  return line==null ? '—' : family==='spread' && line>0 ? '+'+line : String(line);
};
const signedOdds = value => number(value)>0 ? '+'+number(value) : savedText(value);
const eastern=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',month:'short',
  day:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit',fractionalSecondDigits:3,timeZoneName:'short'});
const clock = value => value && Number.isFinite(Date.parse(value)) ? eastern.format(new Date(value)) : 'Not recorded';

function scheduleDifference(seconds, tolerance) {
  const direction=seconds>0 ? 'later' : 'earlier';
  const magnitude=Math.abs(seconds);
  const delta=magnitude%60 ? magnitude+' s' : magnitude/60+' min';
  return delta+' '+direction+' · '+(magnitude<=tolerance ? 'within' : 'outside')+' '+tolerance/60+' min tolerance';
}

function referencePrices(prices, family) {
  const lineLabel=family==='total' ? 'Total' : family==='spread' ? 'Signed spread' : 'Line';
  return table(['Side',lineLabel,'American odds','Source clock','Received'],prices.map(quote=>[
    quote.side,marketLine(quote.line,family),signedOdds(quote.price_american),clock(quote.source_at),clock(quote.received_at),
  ]));
}

function paint(body,audit,path) {
  const quote=audit.decision_quote;
  const submit=audit.simulated_submission;
  const direct=audit.direct_sportsbook;
  const ref=quote.reference;
  body.replaceChildren(node('h3','Decision quote'),pairs({
    'Decision recorded':clock(quote.decision_at),
    'Novig ask':price(quote.book?.ask_price),
    ...(quote.sizing_basis==='net_win' ? {
      'Sizing basis':amount(quote.target_profit_usd)+' net win',
      'Approved limit':price(quote.approved_limit_price),
      'Effective price with fees':price(quote.effective_price),
      'All-in cost':amount(quote.cash_commitment_usd),
      'Book valid until':clock(quote.book_valid_until),
      'Reference valid until':clock(quote.reference_valid_until),
    } : {}),
    'Best ask (native contracts)':savedText(quote.book?.available_best_ask_quantity),
    'Intended quantity':savedText(quote.intended_native_quantity),
    'Modeled fee':amount(quote.modeled_fee_usd),
    'Net EV':pct(quote.modeled_net_ev),
    'Novig book received':clock(quote.book?.received_at),
    'Reference sportsbook':ref?.book ? venue(ref.book) : 'Unavailable',
    'Fair probability':pct(ref?.fair_probability),
  }));
  if (ref?.prices?.length) body.append(referencePrices(ref.prices,ref.market?.family || quote.market?.family));
  body.append(node('h3','Simulated submission'),pairs({
    'Evidence':statusLabel(submit.evidence_kind || submit.status),
    'Result':statusLabel(submit.status),
    ...(submit.reason ? {'Reason':reasonLabel(submit.reason)} : {}),
    'Checked':clock(submit.captured_at),
    'Novig ask':price(submit.book?.ask_price),
    'Best ask (native contracts)':savedText(submit.book?.available_best_ask_quantity),
    'Intended quantity':savedText(submit.intended_native_quantity),
    'Modeled fee':amount(submit.modeled_fee_usd),
    'Net EV at original fair probability':pct(submit.modeled_net_ev),
  }),node('h3','Direct sportsbook check'),pairs({
    'Evidence':statusLabel(direct.status),
    ...(audit.original_direct_sportsbook ? {'Comparison basis':'Recalculated from the saved capture'} : {}),
    ...(direct.reason ? {'Reason':reasonLabel(direct.reason)} : {}),
    'Captured':clock(direct.captured_at),
    ...(direct.kickoff_at ? {'Sportsbook kickoff':clock(direct.kickoff_at),
      'Reference kickoff':clock(quote.source_start_at)} : {}),
    ...(direct.schedule_offset_seconds ? {'Kickoff difference':scheduleDifference(
      direct.schedule_offset_seconds,direct.schedule_tolerance_seconds)} : {}),
    'Time from decision quote':direct.pairing_seconds==null ? 'Unavailable' : direct.pairing_seconds+' s',
    'Pairing tolerance':direct.tolerance_seconds==null ? 'Unavailable' : direct.tolerance_seconds+' s',
    ...(direct.fair_probability!=null ? {'Direct fair probability':pct(direct.fair_probability)} : {}),
    'Net EV at direct fair probability':pct(direct.modeled_net_ev),
  }));
  if (direct.prices?.length) body.append(referencePrices(direct.prices,direct.family || quote.market?.family));
  if (typeof direct.url==='string' && /^https:\/\//i.test(direct.url)) body.append(link('Open sportsbook page',direct.url));
  if (direct.screenshot_available) {
    const image=node('img');
    image.alt='Saved screenshot of the sportsbook line';
    image.loading='lazy';
    image.src=path+'/screenshot';
    image.className='experiment-audit-screenshot';
    body.append(image);
  }
  if (audit.attribution?.length)
    body.append(node('p',audit.attribution.map(value=>differenceNames[value] || reasonLabel(value)).join(' · ')));
  body.append(link('Open frozen evidence (JSON)',path));
}

export function priceAudit(campaignId,ticketId) {
  const path='/api/research/workspace/campaigns/'+encodeURIComponent(campaignId)+
    '/price-audit/'+encodeURIComponent(ticketId);
  const panel=node('details',undefined,'experiment-price-audit');
  const body=node('div');
  const status=node('p');
  status.setAttribute('role','status');
  panel.append(node('summary','Price audit'),status,body);
  let waiting=false;
  panel.addEventListener('toggle',async()=>{
    if (!panel.open || waiting) return;
    waiting=true;
    status.textContent='Reading retained price audit…';
    try {
      const {audit}=await readJSON(path);
      status.textContent=audit ? '' : 'No frozen price audit was recorded for this decision.';
      if (audit) paint(body,audit,path);
    } catch (error) {
      status.textContent='Price audit unavailable. Reopen to retry.';
    } finally {
      waiting=false;
    }
  });
  return panel;
}
