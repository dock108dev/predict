import {link,node,pairs,pct,readJSON,time,usd} from './workspace-ui.js';
import {showNovigReport} from './novig-week-report.js';

const base='/api/research/workspace';
const weekPath=base+'/novig-week';
const marketNames={moneyline:'Moneyline',spread:'Spread',total:'Total'};
const variantNames={win_25:'Win $25 baseline',win_5:'Win $5 comparison',post_only:'Post-only comparison'};
const post = (path, body) => readJSON(path,{
  method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body),
});

function experimentLink(campaign,view) {
  return '/experiments?'+new URLSearchParams({campaign,view});
}

export async function showNovigWeek(panel, campaign, onUnavailable) {
  panel.append(node('h2','Novig · Final 10 Minutes'));
  const status=node('p','Reading saved experiment…');
  status.setAttribute('role','status');
  const content=node('div');
  panel.append(status,content);
  const refresh=node('button','Refresh status');
  refresh.type='button';
  refresh.onclick=()=>load();

  function paint(value) {
    if (!panel.isConnected) return;
    const {collector,state}=value;
    if (state==='archived') return onUnavailable(true);
    status.textContent={unconfigured:'Ready to start',active:'Taking paper decisions',
      expired:'Ended · saved tickets remain available for grading',stopped:'Stopped'}[state] || 'Status unavailable';
    content.replaceChildren(pairs({
      'Venue':'Novig',
      'Markets':'Full-game main moneyline, spread and total',
      'Decision window':'Last 10 minutes before confirmed kickoff',
      'Posted odds':'−300 through +300',
      'Minimum net EV':'Strictly above 3%',
      'Execution':'Paper only',
      ...(value.activation_at ? {'Started (Eastern)':value.activation_at_eastern,
        'Ends (Eastern)':value.expires_at_eastern} : {'Duration':'168 hours from activation'}),
    }));
    const variants=node('ul');
    for (const variant of value.variants || []) {
      const item=node('li');
      const title=variantNames[variant.key] || variant.name;
      item.append(variant.id ? link(title,experimentLink(variant.id,'games')) : node('span',title));
      variants.append(item);
    }
    if (!variants.childElementCount) {
      for (const title of Object.values(variantNames)) variants.append(node('li',title));
    }
    content.append(variants);
    if (state==='unconfigured') {
      const start=node('button','Start paper week','control-primary');
      start.type='button';
      start.onclick=async()=>{
        start.disabled=true;
        status.textContent='Starting paper week…';
        try {
          paint(await post(weekPath,{}));
        } catch(error) {
          if (error.status===404 && panel.isConnected) return onUnavailable();
          status.textContent=error.message;
          start.disabled=false;
        }
      };
      content.append(start);
      return;
    }
    const due=collector?.due_games;
    content.append(pairs({
      'Collector checked':collector?.checked_at ? time(collector.checked_at) : 'Awaiting acknowledgement',
      'Currently eligible':due == null ? 'Awaiting schedule evaluation' :
        due===0 ? 'No eligible games right now' : String(due),
      'Next scheduled window':collector?.next_window_at ? time(collector.next_window_at) :
        collector?.checked_at ? 'None on the confirmed slate' : 'Awaiting schedule evaluation',
    }));
    if (value.id) {
      const actions=node('div',undefined,'workspace-links');
      actions.append(link('Open results',experimentLink(value.id,'results'),'research-button'),
        link('Convert to live',experimentLink(value.id,'convert-to-live'),'research-button'),refresh);
      if (value.previous_experiment_id) actions.append(link('Previous Paper run',
        experimentLink(value.previous_experiment_id,'novig-week'),'research-button'));
      if (campaign) actions.append(link('Current Paper run','/experiments?view=novig-week','research-button'));
      const report=node('section',undefined,'experiment-section');
      content.append(actions,report);
      void showNovigReport(report,value.id,onUnavailable);
    }
  }

  async function load() {
    refresh.disabled=true;
    status.textContent='Reading saved experiment…';
    try {
      paint(await readJSON(campaign ? weekPath+'?'+new URLSearchParams({campaign}) : weekPath));
    } catch (error) {
      if (error.status===404 && panel.isConnected) return onUnavailable();
      status.textContent=error.message;
      content.append(refresh);
    } finally {
      refresh.disabled=false;
    }
  }
  await load();
}

const riskFields=[
  ['per_order_budget','Budget per order ($)','money'],
  ['per_game_budget','Budget per game ($)','money'],
  ['open_exposure_budget','Open exposure budget ($)','money'],
  ['daily_loss_limit','Daily loss limit ($)','money'],
  ['minimum_ev','Minimum EV (%)','percent'],
  ['price_movement_limit','Price movement limit (%)','percent'],
  ['pregame_cutoff_seconds','Pregame cutoff before kickoff (seconds)','seconds'],
];

export function paperConnectionStatus(connection) {
  if (connection?.state==='verified') return 'Signed Paper connection verified';
  if (connection?.state==='saved_verification') return 'Saved Paper fill verified';
  if (connection?.state==='accessible_unverified') return 'Paper credentials accepted · fill verification pending';
  if (connection?.state==='configured_unverified') return 'Paper credentials configured · verification pending';
  if (connection?.check_reason==='timeout') return 'Paper recheck timed out';
  if (connection?.check_reason==='response_too_large') return 'Paper recheck response exceeded the limit';
  if (connection?.check_reason==='readback_unavailable') return 'Paper recheck unavailable';
  return 'Paper trading credentials unavailable';
}

function writeRisk(form) {
  const data=new FormData(form);
  const risk={eligible_markets:data.getAll('eligible_markets')};
  for (const [key,,kind] of riskFields) {
    const text=String(data.get(key) || '');
    risk[key]=text ? kind==='percent' ? scaleDecimal(text,-2) : kind==='seconds' ? Number(text) : text : null;
  }
  return risk;
}

function scaleDecimal(text, places) {
  const match=/^(\d*)(?:\.(\d*))?$/.exec(String(text));
  if (!match) return String(Number(text)*10**places);
  const [,whole,fraction='']=match;
  const digits=whole+fraction;
  const point=whole.length+places;
  const left=(point<=0 ? '0' : digits.slice(0,point).padEnd(point,'0')).replace(/^0+(?=\d)/,'');
  const right=(point<0 ? '0'.repeat(-point)+digits : digits.slice(point)).replace(/0+$/,'');
  return (left || '0')+(right ? '.'+right : '');
}

export function convertToLive(content,campaign,initial) {
  const path=base+'/campaigns/'+campaign.id+'/convert-to-live';
  const panel=node('section',undefined,'experiment-section');
  const status=node('p');
  status.setAttribute('role','status');
  const body=node('div');
  panel.append(node('h2','Convert to live'),status,body);
  content.append(panel);

  function paint(preview, message='') {
    const {configuration, paper_connection:connection, mock_validation:mock}=preview;
    const risk=preview.risk || configuration?.risk || {};
    const strategy=preview.strategy || configuration?.strategy || {};
    status.textContent=message;
    body.replaceChildren(pairs({
      'Source experiment':campaign.name,
      'Target connection':'Novig Live',
      'Live state':configuration ? 'Disarmed · version '+configuration.version : 'Disarmed preview',
      'Approval mode':'Approve each order',
      'Paper connection':paperConnectionStatus(connection),
      'Sizing':strategy.target_profit_usd == null ? 'Inherited from the saved experiment' :
        'Target win '+usd(strategy.target_profit_usd),
      ...(strategy.minimum_ev != null ? {'Inherited minimum EV':pct(strategy.minimum_ev)} : {}),
      ...(strategy.venue_policy?.allow?.includes('novig') ? {'Source venue':'Novig'} : {}),
      ...(strategy.pregame_window_seconds===600 ? {'Source decision window':'Final 10 minutes before kickoff'} : {}),
    }));
    const form=node('form',undefined,'campaign-form');
    const fields=node('div',undefined,'campaign-fields');
    for (const [key,title,kind] of riskFields) {
      const label=node('label',title);
      const input=node('input');
      const saved=risk[key];
      Object.assign(input,{name:key,type:'number',min:'0',step:kind==='seconds' ? '1' : 'any',
        value:saved == null ? '' : kind==='percent' ? scaleDecimal(saved,2) : String(saved)});
      if (kind==='money') Object.assign(input,{min:'0.01',step:'0.01'});
      if (kind==='seconds') input.required=true;
      label.append(input);
      fields.append(label);
    }
    const markets=node('fieldset',undefined,'experiment-live-markets');
    markets.append(node('legend','Eligible markets'));
    for (const key of preview.supported_markets || Object.keys(marketNames)) {
      const label=node('label');
      const input=node('input');
      Object.assign(input,{type:'checkbox',name:'eligible_markets',value:key,
        checked:(risk.eligible_markets || Object.keys(marketNames)).includes(key)});
      label.append(input,document.createTextNode(' '+(marketNames[key] || key)));
      markets.append(label);
    }
    const actions=node('div',undefined,'workspace-links');
    const save=node('button','Save disarmed configuration','control-primary');
    save.type='submit';
    actions.append(save);
    if (configuration) {
      const verify=node('button','Verify with mock');
      verify.type='button';
      verify.onclick=()=>update({action:'verify_mock'},'Running mock execution…','Mock execution verified.');
      actions.append(verify);
    }
    form.append(fields,markets,actions);
    form.onsubmit=event=>{
      event.preventDefault();
      void update({risk:writeRisk(form)},'Saving disarmed configuration…','Disarmed configuration saved.');
    };
    body.append(form);
    if (mock?.verified) body.append(pairs({
      'Mock verification':'Verified',
      'Final mock order state':mock.state,
      'Filled native quantity':mock.filled_quantity,
      'Reconciled fee':usd(mock.actual_fee),
    }));
    body.append(link('View Paper controls','/admin?section=operations#execution'));

    async function update(request, pending, success) {
      const controls=[...form.elements].filter(control=>!control.disabled);
      for (const control of controls) control.disabled=true;
      status.textContent=pending;
      try {
        const response=await post(path,request);
        paint(response,success);
        body.querySelector('button')?.focus();
      } catch (error) {
        status.textContent=error.message;
        for (const control of controls) control.disabled=false;
      }
    }
  }
  paint(initial);
}
