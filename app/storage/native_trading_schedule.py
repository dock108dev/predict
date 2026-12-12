"""Group published schedule occurrences for Dashboard readers."""

from collections import defaultdict

from .pregame_clock import KICKOFF_TOLERANCE
from .store import stamp


def schedule_display(games, represented=None, *, represented_only=False):
    """Group known schedule occurrences without changing any offer identities."""
    from app.collection.native_trading_identity import _roles
    from app.collection.sportsgameodds_current_rows import (
        linked_event_ids,
        participant_ids,
    )
    from app.normalization.college_registry import sgo_registry

    occurrences, linked = [], defaultdict(list)
    for game in games:
        league, kickoff, event_id = (
            game["league"],
            stamp(game["kickoff"]),
            game["event_id"],
        )
        home, away = game.get("home"), game.get("away")
        teams = game.get("teams")
        if isinstance(teams, dict) and all(
            isinstance(teams.get(side), dict)
            and isinstance(teams[side].get("name"), str)
            for side in ("home", "away")
        ):
            roles = participant_ids(teams, league, event_id, sgo_registry())
            event = dict(
                roles,
                id=event_id,
                competition=league,
                scheduled_start=kickoff,
                participants={
                    teams[side]["name"]: roles[side] for side in ("home", "away")
                },
            )
            roles, _ = _roles(event, "sportsgameodds")
            home, away = roles["home"], roles["away"]
        matchup = (
            (home, away, game.get("game_number")) if home and away else (event_id,)
        )
        occurrences.append((league, kickoff, matchup, game))
        novig = game.get("linked_novig")
        if not novig and isinstance(game.get("novig_link"), dict):
            novig = linked_event_ids({"novig": game["novig_link"]}).get("novig_event")
        if novig:
            linked[league, kickoff, f"novig:{novig}"].append(matchup)

    groups = []
    latest = {}
    for league, kickoff, matchup, game in sorted(
        occurrences, key=lambda occurrence: occurrence[1]
    ):
        # The retained exact Novig link also covers an abbreviated display name.
        anchors = linked.get((league, kickoff, game["event_id"]), ())
        if len(anchors) == 1:
            matchup = anchors[0]
        key = league, matchup
        sources = latest.get(key)
        # Bound the whole group so a chain of small offsets cannot join distant games.
        if sources is None or kickoff - sources[0][0] > KICKOFF_TOLERANCE:
            sources = latest[key] = []
            groups.append(sources)
        sources.append((kickoff, game))

    schedule, missing = [], []
    for sources in groups:
        has_offers = any(
            game["has_offers"]
            if represented is None
            else (game["event_id"], kickoff) in represented
            for kickoff, game in sources
        )
        if represented_only and not has_offers:
            continue
        trails = {
            game["trail_event_id"] for _, game in sources if game.get("trail_event_id")
        }
        kickoff, picked = next(
            (
                (kickoff, game)
                for kickoff, game in sources
                if game.get("trail_event_id")
            ),
            sources[0],
        )
        item = dict(
            event_id=picked["event_id"],
            league=picked["league"],
            title=picked.get("schedule_title") or picked["title"],
        )
        item.update(
            kickoff=kickoff.isoformat(),
            trail_event_id=next(iter(trails)) if len(trails) == 1 else None,
        )
        schedule.append(item)
        if not has_offers:
            missing.append(item)
    schedule.sort(key=lambda game: stamp(game["kickoff"]))
    missing.sort(key=lambda game: stamp(game["kickoff"]))
    return schedule, missing
