"""Project same-game coverage from saved official-depth paper evidence."""

from collections import Counter

from app.collection.official_experiment_depth import VENUES


def game_rows(games, admitted, selected):
    admitted_counts = Counter((ticket['game_id'], ticket['venue']) for ticket in admitted)
    selected_counts = Counter((ticket['game_id'], ticket['venue']) for ticket in selected)
    for game in games:
        game_id = game['game_id']
        audit = (game.get('native_retention_audit') or {}).get('venues') or {}
        gaps = game.get('native_source_gaps') or {}
        depth_status = game.get('native_depth_status')
        pending = game['status'] in ('pending', 'claimed')
        replayed = depth_status == 'official_depth_replayed'
        venues = []
        for venue in VENUES:
            stats = audit.get(venue)
            qualified = admitted_counts[game_id, venue]
            reason = gaps.get(venue) or gaps.get('scope')
            family_gaps = {key.split(':', 1)[1]: value for key, value in gaps.items()
                           if key.startswith(venue + ':')}
            exclusions = Counter(stats['exclusions']) if stats else Counter()
            if stats and stats.get('control_exclusion_reason'):
                exclusions[stats['control_exclusion_reason']] += 1
            if qualified:
                state = 'qualified'
            elif pending:
                state = 'pending'
            elif not replayed:
                state, reason = 'missing', depth_status or game.get('reason') or game['status']
            elif stats and stats['qualifying_candidates']:
                state = 'eligibility_excluded'
            elif stats and stats['full_size_in_band_candidates']:
                state = 'below_ev'
            elif stats:
                state = 'no_full_size'
            elif reason or family_gaps:
                state = 'missing'
            else:
                state = 'counts_unavailable'
            venues.append(dict(venue=venue, state=state, reason=reason, family_gaps=family_gaps, exclusions=dict(exclusions),
                               observed_candidates=stats['observed_candidates'] if stats else None,
                               full_size_in_band_candidates=stats['full_size_in_band_candidates'] if stats else None,
                               qualified_candidates=qualified, selected_tickets=selected_counts[game_id, venue]))
        yield dict(game_id=game_id, title=game.get('title'), league=game.get('league'),
                   starts_at=game.get('starts_at'), target_at=game.get('target_at'), pending=pending,
                   replayed=replayed, decision_mode=game.get('decision_mode'), venues=venues)


def summarize(games):
    elapsed = [game for game in games if not game['pending']]
    venues = []
    for index, venue in enumerate(VENUES):
        rows = [game['venues'][index] for game in elapsed]
        gaps, exclusions = Counter(), Counter()
        for row in rows:
            gaps.update({row['reason'], *row['family_gaps'].values()} - {None})
            exclusions.update(row['exclusions'])
        venues.append(dict(venue=venue,
            audited_games=sum(row['observed_candidates'] is not None for row in rows),
            games_with_full_size=sum(bool(row['full_size_in_band_candidates'] or row['qualified_candidates'])
                                     for row in rows),
            missing_games=sum(row['state'] == 'missing' for row in rows),
            unknown_games=sum(row['state'] == 'counts_unavailable' for row in rows),
            full_size_in_band_candidates=sum(row['full_size_in_band_candidates'] or 0 for row in rows),
            qualified_candidates=sum(row['qualified_candidates'] for row in rows),
            selected_tickets=sum(row['selected_tickets'] for row in rows),
            gaps=dict(gaps), exclusions=dict(exclusions)))
    return dict(elapsed_games=len(elapsed), replayed_games=sum(game['replayed'] for game in elapsed),
                pending_games=len(games) - len(elapsed), venues=venues)
