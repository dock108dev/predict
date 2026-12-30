// Prospective controls and diagnostic projections. Display filters never enter a write.
import {count,link,money,node,pct,readJSON,table} from './workspace-ui.js';

export const markets=settings=>['markets-1','markets-2'].includes(settings.version);
export const reviewing=settings=>settings.version==='markets-2';
const note=text=>node('p',text,'experiment-note');
const priorities={main_first:'Main first',highest_ev:'Highest EV'};
const signed=value=>value>0?'+'+value:String(value).replace('-','−');
const choices={
  venues:{kalshi:'Kalshi',polymarket_us:'Polymarket US'},
  markets:{moneyline:'Moneyline',spread:'Spread',total:'Total'},
  roles:{main:'Main',alternate:'Alternate'},
  sports:{american_football:'Football',basketball:'Basketball',ice_hockey:'Hockey',baseball:'Baseball'},
  leagues:Object.fromEntries(['NFL','NCAAF','NBA','NCAAB','NHL','MLB'].map(key=>[key,key])),
};
const fields={
  minimum_ev_bps:['Minimum EV (%)',0.01,100,100],risk_cents:['All-in risk ($)',0.01,10,100],
  min_odds:['Minimum odds',-300,300],max_odds:['Maximum odds',-300,300],
  main_minutes:['Main opens (min)',6,1440],alternate_minutes:['Alternate opens (min)',6,1440],
  stop_minutes:['Close (min)',5,1439],minimum_quantity:['Minimum at best price',0,1000000],
};
const caption=key=>fields[key]?.[0]||({venues:'Exchanges',markets:'Markets',roles:'Lines',
  sports:'Sports',leagues:'Leagues',priority:'Selection priority'})[key]||key;
const display=(key,value)=>{
  if (choices[key]) return value.map(v=>choices[key][v]||v).join(', ')||'Any';
  if (key==='priority') return priorities[value];
  if (key==='minimum_ev_bps') return pct(value/10000);
  if (key==='risk_cents') return money(value/100);
  if (key.endsWith('_odds')) return signed(value);
  return count(value);
};
export function triggerSummary(rules) {
  return ['venues','markets','roles','sports','leagues','priority',...Object.keys(fields)]
    .map(key=>caption(key)+' · '+display(key,rules[key])).join('  /  ');
}

export function reviewTerms(reviewer) {
  return [
    'Capture positive pregame Markets offers before purchase filters. The posted model targets $25 net. Novig, custom sizing and display-only calculations are outside the automated trading model.',
    'Future paper triggers · Version '+reviewer.rule_id+' · '+triggerSummary(reviewer.rules),
    'Automatic checks can consume sportsbook credits under your existing limits. Ordinary collection takes priority. Changing the view cannot change trading.',
    'Paper only. One simulated fill per game across exchanges. Both fresh independent checks must pass within five seconds. Execution needs a separate fresh book within five more seconds or sooner if evidence expires or trading closes.',
    'Stop blocks new checks and purchases. Ordinary collection may still settle trades or correct grades.',
  ];
}

function button(text,onclick,style) {
  const el=node('button',text,style);
  el.type='button';
  el.onclick=onclick;
  return el;
}

function ruleDetails(row,when,load) {
  const panel=node('details');
  panel.append(node('summary','Version '+row.id+' · '+(row.effective_at?when(row.effective_at):'Starting defaults')),
    table(['Trigger','Saved value'],Object.entries(row.rules).map(([key,value])=>[caption(key),display(key,value)])));
  if (load) panel.append(button('Use version '+row.id+' in draft',()=>load(row.rules)));
  return panel;
}

export function settingsPanel(data,{api,block,navigate,when,choose}) {
  const {reviewer:r}=data;
  if (!r?.rules) return block('Trigger settings',note('Settings unavailable. Refresh before editing.'));
  const current=data.run?.id===data.current?.id;
  const prior=block('Version history',note('Saved versions are immutable. Applying an earlier version creates a new version.'));
  if (!current) {
    prior.append(...r.history.map(row=>ruleDetails(row,when)));
    return prior;
  }
  const form=node('form',undefined,'review-editor');
  const values=new Map();
  const settings=node('div',undefined,'review-inputs');
  for (const [key,[label,min,max,scale=1]] of Object.entries(fields)) {
    const input=node('input');
    Object.assign(input,{type:'number',required:true,min,max,step:1/scale});
    const wrapper=node('label',label);
    wrapper.append(input);
    settings.append(wrapper);
    values.set(key,{set:n=>input.value=scale===1?n:(n/scale).toFixed(2),get:()=>Math.round(input.valueAsNumber*scale)});
  }
  const priority=choose('Selection priority',Object.entries(priorities),r.rules.priority);
  settings.append(priority.label);
  values.set('priority',{set:v=>priority.select.value=v,get:()=>priority.select.value});
  const groups=node('div',undefined,'review-groups');
  for (const [key,options] of Object.entries(choices)) {
    const field=node('fieldset');
    field.append(node('legend',caption(key)+(['sports','leagues'].includes(key)?' · none means any':'')));
    const inputs=Object.entries(options).map(([value,label])=>{
      const wrap=node('label'), input=node('input');
      input.type='checkbox';
      input.value=value;
      wrap.append(input,label);
      field.append(wrap);
      return input;
    });
    values.set(key,{set:arr=>inputs.forEach(i=>i.checked=arr.includes(i.value)),get:()=>inputs.filter(i=>i.checked).map(i=>i.value)});
    groups.append(field);
  }
  const status=node('p');
  status.setAttribute('role','status');
  const result=node('div',undefined,'review-preview');
  let request=0;
  const invalidate=()=>{
    request++;
    result.replaceChildren();
    status.textContent='Draft only · Preview changes before applying.';
  };
  const load=rules=>{
    invalidate();
    for (const [key,input] of values) input.set(rules[key]);
    form.querySelector('input').focus();
  };
  for (const [key,input] of values) input.set(r.rules[key]);
  const controls=node('div',undefined,'workspace-links');
  const preview=node('button','Preview changes','control-primary');
  controls.append(preview,button('Preview defaults',()=>{ load(r.defaults);form.requestSubmit(); }),
    button('Discard draft',()=>load(r.rules)));
  form.append(settings,note('Use American odds from −300 to −101 or +100 to +300. Windows count back from kickoff. Close is exclusive and at least five minutes before start. EV rounds half up to two decimals. Main first prefers verified mains, then the nearest alternate in each market. Highest EV compares all eligible lines.'),
    groups,controls,status,result);
  form.oninput=invalidate;
  form.onsubmit=async event=>{
    event.preventDefault();
    const id=++request;
    const draft=Object.fromEntries([...values].map(([key,v])=>[key,v.get()]));
    const send=(action,rules)=>readJSON(api,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action,expected_run:data.run?.id??null,rule_id:r.rule_id,rules})});
    result.replaceChildren();
    status.textContent='Checking retained evidence…';
    try {
      const response=await send('preview_rules',draft);
      if (!form.isConnected||id!==request) return;
      const changes=Object.entries(response.changes);
      status.textContent=changes.length?'Preview · No changes saved':'Draft matches the active version.';
      if (changes.length) result.append(table(['Trigger','Current','Draft'],changes.map(([key,[before,after]])=>[
        caption(key),display(key,before),display(key,after)])));
      result.append(note('Latest '+count(response.evaluated)+' retained revisions (up to 500), evaluated at observation time · '+count(response.before)+' met current triggers · '+
        count(response.after)+' meet the draft. This cannot simulate fresh prices, verification capacity or fills.'));
      if (!changes.length) return;
      const save=button('Apply to future decisions',async()=>{
        if (id!==request||!form.isConnected) return;
        for (const field of form.querySelectorAll('input,select,button')) field.disabled=true;
        status.textContent='Saving the next version…';
        try {
          await send('apply_rules',response.rules);
          if (form.isConnected) navigate({view:'availability',paper:'1',panel:'settings'});
        } catch(error) {
          status.textContent='Save unconfirmed. '+error.message+' Refresh to check the active version before editing again.';
          result.replaceChildren(link('Read active version','/experiments?view=availability&paper=1&panel=settings','research-button'));
        }
      },'control-primary');
      result.append(save);
    } catch(error) {
      if (id===request) status.textContent='Preview unavailable. '+error.message;
    }
  };
  prior.append(...r.history.map(row=>ruleDetails(row,when,load)));
  return block('Future triggers · Version '+r.rule_id,
    note('Applies prospectively to Paper Trading. Apply when delivery and checks are idle. Saving never starts the reviewer or changes a saved decision. Filters on other pages only change the display.'),
    note('Full games only. Fees included. Full legal quantity, two complete trusted pairs on the exact line, both independent checks and separate execution remain required. One fill per game.'),
    note('Main first takes the highest verified EV among mains. Otherwise choose the nearest alternate per market, then fair probability closest to 50%. Ties favor higher EV, then offer ID.'),
    form,prior);
}

export function diagnosticsPanel(data,{block,title,url,when}) {
  if (!data.reviewer?.incidents) return block('Incidents',note('Diagnostics unavailable.'));
  const {incidents,storage:s}=data.reviewer;
  const section=block('Incidents',note('Full run · A single request can affect multiple opportunities. Recovery requires a comparable success at the same stage. Silence, a provider response or an economic rejection alone cannot establish recovery.'));
  const witness={admission:'Admission',exchange:'Timely price and depth confirmation',
    sportsbook:'Timely sportsbook confirmation',combined:'Qualified comparison member',
    execution:'Simulated fill',grading:'Resolved grade'};
  if (!incidents.length) section.append(note('No incidents attributed in the recorded evidence.'));
  for (const i of incidents) {
    const panel=node('details',undefined,'review-fault');
    const partial=i.state!=='recovered'&&(i.response_at||i.economic_at);
    panel.append(node('summary',title(i.state)+' · '+title(i.cause)+' · '+count(i.intervals)+' affected'+
      (partial?' · Still open':'')),
      note(title(i.source)+' · '+title(i.stage)+' · '+title(i.scope)),
      note('First failure '+when(i.first_at)+' · Last failure '+when(i.last_at)));
    if (i.response_at) panel.append(note('Provider responded (HTTP 200) · '+when(i.response_at)));
    if (i.economic_at) panel.append(note('Economic rejection · '+title(i.economic_reason)+' · '+when(i.economic_at)));
    panel.append(note((witness[i.stage]||'Comparable success')+' · '+when(i.success_at)+
      (i.state==='recurring'?' · Failed again since then':'')),
      note('Full run · '+count(i.games)+(i.games===1?' game · ':' games · ')+(i.requests==null?'Unavailable':count(i.requests))+' failed requests · '+
        (i.eligible?count(i.intervals)+' / '+count(i.eligible)+' ('+pct(i.intervals/i.eligible)+')':'Rate unavailable')+
        ' · First to last occurrence '+count(i.duration_seconds)+' s'),
      note('Affected intervals by run half · First '+(i.prior==null?'Unavailable':count(i.prior))+
        ' · Second '+(i.recent==null?'Unavailable':count(i.recent))),
      node('p',i.action),link('Inspect affected opportunities',url({run:data.run.id,panel:'positive',incident:i.id,
        cut:data.market_opportunities.cut}),'research-button'));
    section.append(panel);
  }
  const mib=n=>(n/1048576).toFixed(2);
  if (s) section.append(block('Shared evidence storage',
    table(['Pool','Used MiB','Limit MiB','Admissible MiB'],['decision','windows','delivery'].map(key=>[
      title(key),mib(s[key].used_bytes),mib(s[key].limit_bytes),mib(s[key].remaining_bytes)])),
    note('Delivery counts toward decisions. Reserved for outstanding work '+mib(s.reservations)+' MiB · Lowest percentage remaining '+title(s.limiting_pool)+
      ' · Oldest pending '+when(s.oldest_pending)),
    note('Decision pool estimate · '+(s.forecast_fills?s.forecast_fills.map(count).join('–')+' additional fills':
      'Unavailable until 10 purchases and a day of attempts')+' · Purchases across runs '+count(s.fills)),
    note('Larger comparisons, delivery limits or low server space can stop admission sooner.')));
  return section;
}
