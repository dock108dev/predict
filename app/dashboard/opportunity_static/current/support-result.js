import {label,link,node,pairs,time} from './workspace-ui.js';

const resultReasons={
  ticket_frozen_provider_occurrence_does_not_match_current_schedule:'Result lookup paused because the provider kickoff changed from this ticket’s recorded kickoff.',
  no_durable_experiment_bet_for_provider_occurrence:'No matching ticket occurrence is eligible for automatic result lookup.',
  sporting_result_not_yet_retained:'No matching result evidence has been retained.',
  sporting_result_not_final:'Awaiting a verified final result.',
  sporting_result_correction_window:'Final recorded. Further scheduled correction checks remain.',
  research_retention_capacity_before_dispatch:'The storage limit prevented the scheduled result check.',
  cancelled:'The game was cancelled. Recorded cancellation evidence remains available.',
  sporting_result_cancelled:'The game was cancelled. Recorded cancellation evidence remains available.',
  sporting_result_canonical_role_mapping_changed:'Participant roles changed. The result needs verification.',
  sporting_result_score_unavailable:'The provider did not supply a usable final score.',
  sporting_result_score_conflict:'The provider supplied conflicting scores.',
};

export function resultCollection(collection) {
  if (!collection) return null;
  const section=node('section');
  const exhausted=collection.state==='exhausted' &&
    ['sporting_result_correction_window','outcome_request_budget_exhausted','postgame_followup_exhausted'].includes(collection.reason);
  section.append(node('p',exhausted ? (collection.result_id ?
    'Scheduled result checks finished. Retained evidence remains available.' :
    'Scheduled result checks finished without matching final evidence.') : resultReasons[collection.reason] ||
    (collection.reason ? 'Result collection · '+label(collection.reason) :
      collection.result_id ? 'Matching result evidence retained.' : 'Awaiting matching result evidence.')));
  const evidence=node('details');
  evidence.append(node('summary','Result source and recorded occurrence'),pairs({
    'Provider':collection.provider === 'sportsgameodds' ? 'SportsGameOdds' : collection.provider,'Provider event':collection.source_event_id,
    'Recorded kickoff':time(collection.starts_at),'Result checks':label(collection.state),
  }));
  const receipt='/api/research/workspace/result-evidence/'+collection.result_id;
  if (/^[a-f0-9]{64}$/.test(collection.result_id)&&collection.evidence_url===receipt) {
    evidence.append(link('Download original result receipt',receipt));
  }
  section.append(evidence);
  return section;
}
