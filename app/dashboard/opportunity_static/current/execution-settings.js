import {byId,link,node,pairs,readJSON} from './workspace-ui.js';
import {dateTime} from './workspace-format.js';
import {paperConnectionStatus} from './novig-experiment.js';

const path='/api/research/workspace/execution';
const root=byId('execution-state');
const button=byId('paper-recheck');
const feedback=byId('paper-recheck-status');
let saved=null;
let rechecking=false;

function render() {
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
