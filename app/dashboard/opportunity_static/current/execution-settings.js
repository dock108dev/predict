import {byId,link,node,pairs,readJSON} from './workspace-ui.js';
import {dateTime} from './workspace-format.js';
import {paperConnectionStatus} from './novig-experiment.js';

async function loadExecutionSettings() {
  const root=byId('execution-state');
  root.textContent='Reading connection and configuration…';
  try {
    const value=await readJSON('/api/research/workspace/execution');
    const entries=value.live_configurations || [];
    const paper=value.paper_connection;
    root.replaceChildren(pairs({
      'Novig Paper':paperConnectionStatus(paper),
      ...(paper?.state==='verified' ? {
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
  } catch (error) {
    root.textContent='Execution settings unavailable. Reload settings to retry.';
  }
}

byId('settings-refresh').addEventListener('click',loadExecutionSettings);
void loadExecutionSettings();
