import {byId,link,node,pairs,readJSON} from './workspace-ui.js';
import {dateTime} from './workspace-format.js';
function paperConnectionStatus(connection) {
  if (connection?.state==='verified') return 'Signed Paper connection verified';
  if (connection?.state==='saved_verification') return 'Saved Paper fill verified';
  if (connection?.state==='accessible_unverified') return 'Paper credentials accepted · fill verification pending';
  if (connection?.state==='configured_unverified') return 'Paper credentials configured · verification pending';
  if (connection?.check_reason==='timeout') return 'Paper recheck timed out';
  if (connection?.check_reason==='response_too_large') return 'Paper recheck response exceeded the limit';
  if (connection?.check_reason==='readback_unavailable') return 'Paper recheck unavailable';
  return 'Paper trading credentials unavailable';
}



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
  feedback.textContent='Stopping new Paper orders…';
  try {
    const value=await readJSON(path+'/paper/control',{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action}),
    });
    saved.paper_automation=value.paper_automation;
    feedback.textContent='New Paper orders are stopped.';
  } catch (error) {
    feedback.textContent=error.message || 'The Novig Paper setting could not be saved.';
  } finally {
    controlPending=false;
    render();
  }
}
let rechecking=false;

function render() {
  const entries=saved.live_configurations || [];
  const paper=saved.paper_connection;
  const verifiedAt=paper?.last_verified_at || paper?.verified_at;
  root.replaceChildren(pairs({
    'Connection':paperConnectionStatus(paper),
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
      const href='/admin?section=support&'+new URLSearchParams({campaign:entry.campaign_id});
      const label=(entry.campaign_name || entry.strategy?.name || 'Source experiment')+
        ' · Disarmed · Version '+entry.version;
      item.append(entry.archived ? label+' · Archived' : link(label,href));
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
    if (control.state==='active') {
      const action='stop';
      const toggle=node('button','Stop Paper orders');
      toggle.type='button';
      toggle.disabled=controlPending;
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
