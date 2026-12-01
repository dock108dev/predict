"""Historical Odds API credential metadata."""
SERVICE='prediction-arb.the-odds-api.free'
ACCOUNT='nfl-pinnacle-readonly'
REFERENCE='keychain:'+SERVICE+'/'+ACCOUNT

def main():
    from app.collection.current_policy import RETIRED_ODDS_REASON

    raise SystemExit(RETIRED_ODDS_REASON)


if __name__ == '__main__':
    main()
