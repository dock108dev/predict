"""Seed earlier owners only on the CI lane's disposable PostgreSQL socket."""
import os
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.comparison import main_first, main_risk
from app.research.workspace import SelectionError
from app.storage import availability, main_sampler, market_delivery, native_trading, paper_configuration, verified_paper
from app.storage.native_trading_dashboard import ALTERNATE_ODDS_LIMIT


def legacy_control(db, action, expected_run):
    if db.info.host != os.environ.get('DA_TEST_PGSOCKET') or not db.info.host.startswith('/tmp/predict-pg-'):
        raise ValueError('Disposable PostgreSQL required')
    with db.transaction():
        db.execute('SELECT pg_advisory_xact_lock(%s)', (native_trading.PUBLICATION_LOCK,))
        prior = paper_configuration.current(db, lock=True)
        if (prior and prior['id']) != expected_run or prior and not prior['stopped_at']:
            raise SelectionError('Another owner is active.')
        settings = availability.SETTINGS
        if action == 'start_paper':
            settings = dict(settings, paper_policy=verified_paper.POLICY, execution_window_ms=5000)
        elif action in ('start_main', 'start_markets'):
            settings = dict(version='availability-2', paper_policy=main_first.POLICY,
                retry_policy=main_sampler.ORIGINAL_RETRY, calculation=main_risk.VERSION, risk_usd='10',
                minimum_ev='3/100', odds=[-300, 300], observation_hours=24, main_minutes=60,
                alternate_minutes=30, stop_minutes=5, cooldown_seconds=int(main_first.COOLDOWN.total_seconds()),
                execution_window_ms=5000, dispatch_target_ms=1000, result_window_ms=5000,
                reference='sportsgameodds', venues=list(availability.VENUES))
            if action == 'start_markets':
                settings.update(version='markets-1', retry_policy=main_sampler.SURPLUS_RETRY, cooldown_seconds=0,
                    discovery='positive_after_fees', net_win_usd='25', alternate_odds_limit=ALTERNATE_ODDS_LIMIT,
                    admission='markets_first')
        elif action != 'start':
            raise ValueError(action)
        run = str(uuid4())
        created = db.execute('INSERT INTO public.availability_run(id,settings) VALUES (%s,%s) RETURNING started_at',
                             (run, Jsonb(settings))).fetchone()
        if action == 'start_markets':
            market_delivery.start(db, run, created['started_at'])
        return dict(run_id=run)
