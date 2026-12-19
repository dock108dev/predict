const providerLabels = {
  service: 'Collection', paper: 'Paper', sportsgameodds: 'SportsGameOdds',
  novig: 'Novig', kalshi: 'Kalshi', polymarket_us: 'Polymarket US',
  prophetx: 'ProphetX', the_odds_api: 'The Odds API',
};

const issueLabels = {
  vacuum_requires_migration_role: 'Database maintenance needed',
  research_sql_runway: 'Database storage limit',
  research_retention_capacity: 'Research storage limit',
  database_unavailable: 'Database unavailable',
  source_commit_failed: 'Source publication failed',
  dashboard_worker_retrying: 'Worker retrying',
  dashboard_worker_failed: 'Worker stopped',
  sgo_account_or_collection_unavailable: 'Account or collection unavailable',
  paper_worker_exited: 'Paper worker stopped',
  decision_commit_failed: 'Paper decision could not save',
  grade_commit_failed: 'Paper grade could not save',
};

export function operatingIssueTitle(issue) {
  const code = issue.code || issue.kind;
  if (code === 'vacuum_requires_migration_role') return issueLabels[code];
  const label = issueLabels[code] || code?.replaceAll('_', ' ');
  return [providerLabels[issue.provider] || issue.provider, label].filter(Boolean).join(' · ') || 'Operating issue';
}

export function groupOperatingIssues(issues, {ignoreProviders = [], requireTimestamp = false} = {}) {
  const latest = [...(issues || [])].reverse().map(issue => ({issue, at: Date.parse(issue.last_at)}));
  latest.sort((left, right) => (Number.isFinite(right.at) ? right.at : 0) - (Number.isFinite(left.at) ? left.at : 0));
  const grouped = new Map();
  for (const {issue, at} of latest) {
    if (ignoreProviders.includes(issue.provider) || requireTimestamp && !Number.isFinite(at)) continue;
    const key = JSON.stringify([issue.provider, issue.code || issue.kind]);
    if (!grouped.has(key)) grouped.set(key, {...issue, occurrences: 0, attempt_ids: []});
    const group = grouped.get(key);
    group.occurrences += Math.max(1, Number(issue.occurrences) || 0);
    if (issue.attempt_id && issue.attempt_id !== issue.runtime_id && !group.attempt_ids.includes(issue.attempt_id)) {
      group.attempt_ids.push(issue.attempt_id);
    }
  }
  return [...grouped.values()];
}
