// Prospective controls and diagnostic projections. Display filters never enter a write.
import {count,link,money,node,pct,readJSON,table} from './workspace-ui.js';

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

function reviewTerms(reviewer) {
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
  const prior=block('Version history',note('Saved versions are immutable. Applying an earlier version creates a new version.'));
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
  const guide=node('details',undefined,'review-guide');
  guide.append(node('summary','How selections work','control-disclosure'),
    note('Full games only. Fees count toward risk. Each fill needs the full legal quantity, two complete trusted pairs on the exact line, both independent checks and separate execution. One fill per game.'),
    note('Main first chooses the main with the highest verified EV. Otherwise it compares the nearest alternate per market by fair probability closest to 50%. Ties favor higher EV, then offer ID. Highest EV compares all eligible lines.'),
    note('Use American odds from −300 to −101 or +100 to +300. EV rounds half up to two decimals. Windows count back from kickoff. Close is exclusive and at least five minutes before start.'));
  form.append(node('h4','Price, risk and timing'),settings,node('h4','Eligible offers'),groups,guide,controls,status,result);
  form.oninput=invalidate;
  form.onsubmit=async event=>{
    event.preventDefault();
    const id=++request;
    const draft=Object.fromEntries([...values].map(([key,v])=>[key,v.get()]));
    const send=(action,rules)=>readJSON(api,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action,expected_run:r.expected_run,rule_id:r.rule_id,rules})});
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
          if (form.isConnected) navigate({panel:'settings'});
        } catch(error) {
          status.textContent='Save unconfirmed. '+error.message+' Refresh to check the active version before editing again.';
          result.replaceChildren(link('Read active version','/paper-trading?panel=settings','research-button'));
        }
      },'control-primary');
      result.append(save);
    } catch(error) {
      if (id===request) status.textContent='Preview unavailable. '+error.message;
    }
  };
  prior.append(...r.history.map(row=>ruleDetails(row,when,load)));
  return block('Future triggers · Version '+r.rule_id,
    note('Changes apply to future offers only. Preview before applying. Wait for delivery and checks to finish. Saving keeps existing decisions and never enables trading.'),
    form,prior);
}

export function paperStatus(state) {
  if (state.legacy) return 'Legacy '+state.legacy+' active';
  if (state.enabled) return 'Enabled';
  if (state.automatic) return 'Automatic start pending';
  return state.schedules.length?'Earlier schedule active':'Off';
}

// Refresh only the current operating state. Dated evidence, exports and
// settings drafts keep their own snapshots. Manual reads supersede a poll.
export function watchPaperState(render) {
  let request, timer;
  async function read() {
    clearTimeout(timer);
    request?.abort();
    const controller=request=new AbortController();
    const limit=setTimeout(()=>controller.abort(),12000);
    let state=null;
    try {
      state=await readJSON('/api/paper-trading/state',{signal:controller.signal});
    } catch {
      // An unavailable read must never clear a blocker or confirm readiness.
    } finally {
      clearTimeout(limit);
    }
    if (request===controller) {
      timer=setTimeout(()=>{if (!document.hidden) void read();},15000);
      render(state);
    }
    return state;
  }
  return read;
}

export function checkStatus(state,failed=false) {
  if (failed) return 'Unconfirmed';
  if (state.halted_at) return 'Blocked';
  return state.can_proceed?'Ready':'Unconfirmed';
}

export function progressSummary(p) {
  if (!p) return '';
  const time=value=>value?new Date(value).toISOString().replace('T',' ').slice(0,19)+' UTC':'Not recorded';
  const mib=value=>(value/1048576).toFixed(1)+' MiB';
  const rate=p.growth.daily_bytes.paper_bytes;
  const days=p.growth.days_left;
  const messages=[
    p.packets+' pending packets · '+p.timers+' timers · Oldest wait '+p.age_seconds+'s',
    'Last consumed '+time(p.consumed_at)+' · Last completed comparison '+time(p.compared_at),
    'Paper storage '+mib(p.usage.paper_bytes)+' · '+mib(p.remaining.paper_bytes)+' available after reservations',
    'Shared SQL '+mib(p.usage.sql_bytes)+' · '+mib(p.remaining.sql_bytes)+' available · Disk free '+mib(p.usage.free_bytes),
    rate==null?'Growth needs an hour of samples':mib(rate)+'/day over '+p.growth.hours+' hours',
    days==null?'Runway unknown':'First projected limit in '+days+' days ('+
      ({paper_bytes:'Paper',sql_bytes:'shared SQL',free_bytes:'disk'})[p.growth.first_limit]+')',
  ];
  if (p.resumed_at) messages.push('Automatic continuation '+time(p.resumed_at)+
    (p.consumed_at?' · Delivery resumed':' · Awaiting first consumption'));
  if (p.warning) messages.push(p.warning);
  return messages.join(' · ');
}

export function paperControls(panel,reload) {
  const actions=panel.querySelector('#paper-actions');
  const notice=panel.querySelector('#paper-notice');
  panel.hidden=false;
  let latest, busy=false;

  function confirmEnable(state) {
    const dialog=node('dialog',undefined,'paper-confirm');
    const heading=node('h2','Enable Paper Trading?');
    heading.id='confirm-title';
    dialog.setAttribute('aria-labelledby',heading.id);
    const buttons=node('div',undefined,'workspace-links');
    buttons.append(button('Cancel',()=>dialog.close()),button('Enable Paper Trading',()=>{
      dialog.close();
      void change(state,'enable');
    },'control-primary'));
    dialog.append(heading,...reviewTerms(state).map(note),buttons);
    dialog.onclose=()=>dialog.remove();
    document.body.append(dialog);
    dialog.showModal();
  }

  function render(state,stale) {
    actions.replaceChildren();
    if (!state) return;
    const active=state.enabled||state.legacy||state.automatic;
    const label=paperStatus(state);
    actions.append(node('strong',(stale?'Last known · ':'')+label));
    if (active) actions.append(button(state.legacy?'Stop legacy '+state.legacy:'Stop Paper Trading',
      ()=>change(state,'stop'),'paper-stop'));
    else if (!stale && state.can_enable) actions.append(button('Enable',()=>confirmEnable(state),'control-primary'));
    for (const item of state.schedules) {
      actions.append(node('strong',item.name),item.cutoff_at?note('Ends '+item.cutoff_at):
        button('Stop schedule',()=>change(state,'stop',item),'paper-stop'));
      if (item.cutoff_at) actions.append(link('Collection controls','/admin?section=operations#collection'),
        link('Order controls','/admin?section=operations#execution'));
    }
  }

  async function change(state,action,schedule) {
    if (busy) return;
    busy=true;
    for (const el of actions.querySelectorAll('button')) el.disabled=true;
    let message='';
    if (action) {
      notice.textContent='Checking the change…';
      const endpoint=schedule?'/api/research/workspace/campaigns/'+schedule.id+'/retire':'/api/admin/paper-trading';
      const payload=schedule?{cutoff_at:null}:{action,expected_run:state.expected_run};
      if (action==='enable') payload.rule_id=state.rule_id;
      try {
        await readJSON(endpoint,{signal:AbortSignal.timeout(15000),method:'POST',
          headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      } catch (error) { message='Command unconfirmed. '+error.message+' Check current status. '; }
    }
    try {
      latest=await readJSON('/api/paper-trading/state',{signal:AbortSignal.timeout(12000)});
      render(latest,false);
      notice.textContent=message+latest.blockers.join(' ');
      if (latest.pipeline) notice.append(note(progressSummary(latest.pipeline)),
        link('Paper capacity and delivery','/admin?section=support&storage=1'));
    } catch {
      render(latest,true);
      notice.textContent=message+'Current state unknown. Reload settings to check. Stop targets only the last known work.';
    } finally { busy=false; }
  }
  reload.addEventListener('click',()=>change());
  window.addEventListener('pageshow',event=>{if (event.persisted) void change();});
  void change();
}
