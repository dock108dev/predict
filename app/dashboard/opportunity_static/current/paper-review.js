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
  stop_minutes:['Close (min)',5,1439],minimum_quantity:['Min. contracts at best price',0,1000000],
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
function button(text,onclick,style) {
  const el=node('button',text,style);
  el.type='button';
  el.onclick=onclick;
  return el;
}

function ruleDetails(row,when,load) {
  const panel=node('details',undefined,'review-version');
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
  const prices=node('div',undefined,'review-inputs');
  const timing=node('div',undefined,'review-inputs');
  for (const [key,[label,min,max,scale=1]] of Object.entries(fields)) {
    const input=node('input');
    Object.assign(input,{type:'number',required:true,min,max,step:1/scale});
    const wrapper=node('label',label);
    wrapper.append(input);
    (key.endsWith('_minutes')?timing:prices).append(wrapper);
    values.set(key,{set:n=>input.value=scale===1?n:(n/scale).toFixed(2),get:()=>Math.round(input.valueAsNumber*scale)});
  }
  const priority=choose('Selection priority',Object.entries(priorities),r.rules.priority);
  timing.append(priority.label);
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
  let outdated=false, saving=false;
  // A refreshed period or rule cannot become the target of an old preview.
  // Keep the actual inputs and focus intact so the owner can compare the draft.
  form.updateAuthority=state=>{
    if (saving) return;
    const changed=!state||r.expected_run!==state.expected_run||r.rule_id!==state.rule_id;
    if (!changed&&!outdated) return;
    request++;
    outdated=changed;
    for (const el of controls.querySelectorAll('button')) el.disabled=changed;
    for (const el of prior.querySelectorAll('button')) el.disabled=changed;
    if (!changed) {
      invalidate();
      return;
    }
    result.replaceChildren(link('Read active version','/paper-trading?panel=settings','research-button'));
    status.textContent=(state?'Period or rules changed.':'Current state unknown.')+
      ' Draft retained. Reading the active version will replace this draft.';
  };
  const invalidate=()=>{
    if (outdated) return;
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
    note('EV rounds half up to two decimals. The purchase window ends at the closing time.'));
  form.append(node('h4','Price and risk'),
    note('After fees · Use American odds from −300 to −101 or +100 to +300. Risk includes fees.'),
    prices,node('h4','Purchase window and priority'),
    note('Minutes before game time. Close at least five minutes before the start.'),
    timing,node('h4','Eligible offers'),groups,guide,controls,status,result);
  form.oninput=invalidate;
  form.onsubmit=async event=>{
    event.preventDefault();
    if (outdated) return;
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
        saving=true;
        for (const field of form.querySelectorAll('input,select,button')) field.disabled=true;
        for (const field of prior.querySelectorAll('button')) field.disabled=true;
        status.textContent='Saving the next version…';
        try {
          await send('apply_rules',response.rules);
          if (form.isConnected) navigate({panel:'settings'});
        } catch(error) {
          status.textContent='Save unconfirmed. '+error.message+' Check the active version before editing again.';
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
    note('Applies to new offers after outstanding checks finish. Saving leaves trading on or off as it is.'),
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
  if (failed) return 'Unknown';
  if (state.halted_at||state.pressure||state.pipeline?.blocked||state.pipeline?.admission_refused) return 'Blocked';
  if (state.delivery_delayed) return 'Delayed';
  // A venue-specific notice can coexist with readiness on another venue.
  if (state.can_proceed) return 'Ready';
  if (state.worker!=='fresh') return 'Unconfirmed';
  return state.blockers.length?'Blocked':'Unconfirmed';
}

export function currentAlerts(state) {
  const alerts=[...state.blockers];
  if (state.halted_at) {
    const halt=alerts.findIndex(text=>text.startsWith('Offer delivery halted'));
    if (halt>0) alerts.unshift(...alerts.splice(halt,1));
  }
  if (state.delivery_delayed&&!state.halted_at) alerts.unshift('Delivery is at least 30 seconds behind.');
  if (state.pipeline?.warning) alerts.push(state.pipeline.warning);
  return [...new Set(alerts)];
}

export function progressDetails(state) {
  const p=state.pipeline;
  const details=node('details',undefined,'paper-progress');
  const time=value=>value?new Date(value).toISOString().replace('T',' ').slice(0,19)+' UTC':'Not recorded';
  const mib=value=>value==null?'Unknown':value&&Math.abs(value)<1048576?
    count(value)+' bytes':(value/1048576).toLocaleString('en-US',{maximumFractionDigits:1})+' MiB';
  const rows=node('dl');
  const fact=(key,value)=>rows.append(node('dt',key),node('dd',value));
  details.append(node('summary',p?'Delivery and capacity':'Status details'),rows);
  fact('Status read',time(state.as_of));
  if (state.enabled||state.legacy) fact('Worker update',time(state.worker_at));
  if (state.collection_at) fact('Collection update',time(state.collection_at));
  if (state.halted_at) fact('Delivery halted',time(state.halted_at));
  if (!p) return details;
  if (p.resumed_at) {
    fact('Automatic continuation',time(p.resumed_at));
    fact('First delivery',p.consumed_at?'Received':'Awaiting first consumption');
  }
  fact('Delivery queue',count(p.packets)+' pending · '+count(p.timers)+' timers · '+mib(p.live_bytes));
  fact('Oldest wait',p.age_seconds==null?'Unknown':count(p.age_seconds)+' s');
  fact('Last consumed',time(p.consumed_at));
  fact('Last completed comparison',time(p.compared_at));
  if (p.admission_refused) fact('New observations','Storage refused an observation');
  for (const [key,label] of [['paper_bytes','Paper storage'],['sql_bytes','Shared SQL'],['free_bytes','Disk']]) {
    fact(label,mib(p.usage[key])+(key==='free_bytes'?' free':' used')+' · '+mib(p.remaining[key])+' available after reserves');
  }
  fact('Reserved for checks',mib(p.reservations));
  const rate=p.growth.daily_bytes.paper_bytes;
  fact('Paper growth',rate==null?'Needs an hour of samples':mib(rate)+'/day over '+p.growth.hours+' hours');
  const limit=({paper_bytes:'Paper',sql_bytes:'Shared SQL',free_bytes:'Disk'})[p.growth.first_limit];
  fact('First projected limit',p.growth.days_left==null?'Unknown':limit+' · '+p.growth.days_left+' days');
  return details;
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
    const version=state.history.find(row=>row.id===state.rule_id);
    dialog.append(heading,
      note('Simulation only. Independent checks use sportsbook credits within your limits. Ordinary collection takes priority.'),
      note('One fill per game across exchanges, up to '+money(state.rules.risk_cents/100)+' including fees. The Markets $25 profit target does not set the fill size.'));
    if (version) dialog.append(ruleDetails(version,value=>new Date(value).toLocaleString('en-US',{timeZone:'UTC',timeZoneName:'short'})));
    dialog.append(note('Both checks must pass within five seconds. Execution needs a fresh book within five more seconds and before the window closes.'),
      note('Stop prevents new checks and fills. Existing trades can still settle or receive corrections.'),buttons);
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
      actions.append(node('strong',item.name),item.cutoff_at?note('Ends '+new Date(item.cutoff_at).toLocaleString('en-US',{timeZone:'UTC',timeZoneName:'short'})):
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
      const progress=progressDetails(latest);
      progress.open=!!notice.querySelector('.paper-progress[open]');
      notice.replaceChildren();
      if (message) notice.append(node('p',message,'paper-alert'));
      if (latest.enabled) notice.append(node('p','New checks · '+checkStatus(latest)+' · Worker · '+latest.worker));
      for (const warning of currentAlerts(latest)) notice.append(node('p',warning,'paper-alert'));
      notice.append(progress);
      if (latest.halted_at) notice.append(link('Inspect halt in Support','/admin?'+new URLSearchParams({
        section:'support',run:latest.expected_run,back:location.pathname+location.search,
      }),'settings-inline-link'));
      if (latest.pipeline) notice.append(link('Paper capacity and delivery','/admin?'+new URLSearchParams({
        section:'support',storage:'1',back:location.pathname+location.search,
      }),'settings-inline-link'));
    } catch {
      render(latest,true);
      notice.textContent=message+'Current state unknown. Reload settings to check. Stop targets only the last known work.';
    } finally { busy=false; }
  }
  reload.addEventListener('click',()=>change());
  window.addEventListener('pageshow',event=>{if (event.persisted) void change();});
  void change();
}
