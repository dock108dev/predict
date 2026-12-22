import {byId,link,node,pairs,readJSON} from './workspace-ui.js';
import {dateTime} from './workspace-format.js';
import {paperConnectionStatus} from './novig-experiment.js';

const path='/api/research/workspace/execution';
const root=byId('execution-state');
const button=byId('paper-recheck');
const feedback=byId('paper-recheck-status');
const automation=byId('paper-automation');
let controlPending=false;
let saved=null;

async function updateAutomation(action) {
  controlPending=true;
  render();
  feedback.textContent=action==='stop' ? 'Stopping new Paper orders…' : 'Activating Novig Paper…';
  try {
    const value=await readJSON(path+'/paper/control',{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action}),
    });
    saved.paper_automation=value.paper_automation;
    feedback.textContent=action==='stop' ? 'New Paper orders are stopped.' : 'Novig Paper is active.';
  } catch (error) {
    feedback.textContent=error.message || 'The Novig Paper setting could not be saved.';
  } finally {
    controlPending=false;
    render();
  }
}
let rechecking=false;

function render() {
  if (document.documentElement.hasAttribute('data-novig-only')) {
    button.hidden=true;
    const reserve=saved.simulated_reserve;
    const fill=saved.paper_connection;
    root.replaceChildren(pairs({
      'Novig Paper':'Submission disabled',
      'Novig Live':'Disarmed',
      'Open simulated exposure':reserve ? '$'+reserve.open_cash : 'Unavailable',
      'Simulated cost today (ET)':reserve ? '$'+reserve.daily_cash : 'Unavailable',
      ...(reserve ? {'Checked':dateTime(reserve.as_of)} : {}),
      ...(fill?.order_id ? {'Last verified Paper fill':dateTime(fill.verified_at),
        'Contracts filled':fill.filled_quantity, 'Paper cost':'$'+fill.actual_cost, 'Paper fee':'$'+fill.actual_fee} : {}),
    }));
    automation.replaceChildren(node('p', 'Simulated fills stay reserved until a matching ticket has a resolved grade.'));
    return;
  }
  const entries=saved.live_configurations || [];
  const paper=saved.paper_connection;
  const verifiedAt=paper?.last_verified_at || paper?.verified_at;
  root.replaceChildren(pairs({
    'Novig Paper':paperConnectionStatus(paper),
    ...(paper?.checked_at ? {'Last recheck':dateTime(paper.checked_at)} : {}),
    ...(verifiedAt ? {'Last verification':dateTime(verifiedAt)} : {}),
    ...(paper?.order_id ? {
      'Last Paper fill':dateTime(paper.verified_at),
      'Contracts filled':paper.filled_quantity,
      'Paper fill cost':'$'+paper.actual_cost,
      'Paper fee':'$'+paper.actual_fee,
    } : {}),
    'Novig Live':entries.length ? 'Disarmed' : 'No configuration saved',
  }));
  if (entries.length) {
    const list=node('ul');
    for (const entry of entries) {
      const item=node('li');
      const href='/experiments?'+new URLSearchParams({campaign:entry.campaign_id,view:'convert-to-live'});
      item.append(link((entry.campaign_name || entry.strategy?.name || 'Source experiment')+
        ' · Disarmed · Version '+entry.version,href));
      list.append(item);
    }
    root.append(list);
  }
  button.disabled=rechecking || paper?.state==='credentials_missing';
  automation.replaceChildren();
  const control=saved.paper_automation;
  if (control) {
    const states={active:'Active',inactive:'Inactive',stopped:'Stopped',expired:'Expired'};
    automation.append(node('h3','Win $25 automation'),pairs({
      'Novig Paper orders':states[control.state],
      ...(control.activated_at ? {'Activated':dateTime(control.activated_at)} : {}),
      ...(control.stopped_at ? {'Stopped':dateTime(control.stopped_at)} : {}),
      'Campaign cutoff':dateTime(control.cutoff_at),
    }));
    if (['active','inactive'].includes(control.state)) {
      const action=control.state==='active' ? 'stop' : 'activate';
      const toggle=node('button',action==='stop' ? 'Stop Paper orders' : 'Activate Paper orders');
      toggle.type='button';
      toggle.disabled=controlPending || action==='activate' && paper?.state==='credentials_missing';
      toggle.addEventListener('click',()=>void updateAutomation(action));
      automation.append(toggle);
    }
  }
}

async function loadExecutionSettings() {
  if (rechecking) return;
  button.disabled=true;
  try {
    saved=await readJSON(path);
    render();
  } catch (error) {
    if (!saved) root.textContent='Execution settings unavailable. Reload settings to retry.';
    else feedback.textContent='Saved execution settings could not be refreshed.';
  }
}

async function recheckPaper() {
  if (!saved || rechecking) return;
  rechecking=true;
  button.disabled=true;
  feedback.textContent='Rechecking saved connection…';
  try {
    const {paper_connection}=await readJSON(path+'/paper/recheck', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:'{}',
    });
    saved.paper_connection=paper_connection;
    feedback.textContent=paper_connection.check_saved===false ? 'The recheck result could not be saved.' : '';
  } catch (error) {
    feedback.textContent='Paper recheck unavailable. Saved evidence is still shown.';
  } finally {
    rechecking=false;
    render();
  }
}

byId('settings-refresh').addEventListener('click',loadExecutionSettings);
button.addEventListener('click',recheckPaper);
void loadExecutionSettings();
