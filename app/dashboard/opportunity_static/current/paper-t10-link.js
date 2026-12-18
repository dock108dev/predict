import {link} from './workspace-ui.js';

export function t10TrailHref(identity = {}) {
  const query = new URLSearchParams({section: 't-10'});
  for (const key of ['event_id', 'campaign_id', 'game_id', 'schedule_id', 'target_at', 'source_start']) {
    if (identity[key]) query.set(key, identity[key]);
  }
  return '/admin?' + query;
}

export function t10TrailLink(identity) {
  return link('T−10 trail', t10TrailHref(identity));
}
