"""Save a replay from retained men’s D1 evidence."""


def main():
    import argparse
    from app.storage.store import connect, encoded
    from app.research.mens_d1 import DAILY
    from app.research.workspace import game_day
    from . import workspace_runs

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Name of the offline evidence database.")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--correct-original", action="store_true",
                       help="Save the retrospective scope correction of the original November 23 run.")
    modes.add_argument("--date", help="Save an opportunity analysis for a verified Eastern game date.")
    modes.add_argument("--retained-provider-date", help="Save a limited analysis of retained odds-provider observations.")
    args = parser.parse_args()
    with connect(args.database) as db:
        if args.correct_original:
            value = workspace_runs.correct_mens_d1_recovery(db)
        elif args.retained_provider_date:
            value = workspace_runs.save_mens_d1_provider_snapshot(db, game_day(args.retained_provider_date))
        else:
            value = workspace_runs.replay(db, game_day(args.date), DAILY, {})
    print(encoded(dict(run=value["run"], population=value["report"]["population"],
                       provider_requests=0, orders_submitted=0)).decode())


if __name__ == "__main__":
    main()
