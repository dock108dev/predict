from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.research.paper_board import QuoteAuthorityBusy, _lock_current_quote, _lock_novig_inputs
from app.storage.native_trading import EXACT_MARKET_LOCK, EXACT_QUOTE_LOCK, PUBLICATION_LOCK
from app.storage.native_trading_sgo_publication import REFERENCE_EVENT_LOCK


def connection(*, busy=None, revision='r1'):
    db = MagicMock()

    def execute(statement, parameters):
        if 'pg_try_advisory' in statement:
            return SimpleNamespace(fetchone=lambda:dict(held=parameters[0]!=busy))
        if 'sgo_quote_revision' in statement:
            return SimpleNamespace(fetchall=lambda:[dict(id='exact-input',revision=revision,is_current=True)])
        return SimpleNamespace()

    db.execute.side_effect = execute
    return db


def args():
    return ('sgo-exact-event',dict(event_id='native-event',market_id='native-market'),
            dict(prices=[dict(input_id='exact-input',input_revision='r1')]))


def test_exact_market_and_reference_fence_ignores_unrelated_global_writer_and_historical_quotes():
    db = connection()
    assert _lock_novig_inputs(db,*args(),confirmations=[dict(input_id='exact-input',input_revision='r1')])
    calls = db.execute.call_args_list
    assert calls[0].args[1] == (EXACT_MARKET_LOCK,'native-event|native-market')
    assert calls[1].args[1] == (REFERENCE_EVENT_LOCK,'sgo-exact-event')
    frame = next(call.args[0] for call in calls if 'public.sgo_event_evidence' in call.args[0])
    assert "kind='frame'" in frame and 'FOR SHARE NOWAIT' in frame
    quotes = next(call.args[0] for call in calls if 'sgo_quote_revision' in call.args[0])
    assert 'AND is_current' in quotes and 'FOR SHARE NOWAIT' in quotes
    assert all('pg_try_advisory_xact_lock_shared(%s)' not in call.args[0] for call in calls)


@pytest.mark.parametrize('busy,reason',[(EXACT_MARKET_LOCK,'exact_market_writer'),
                                        (REFERENCE_EVENT_LOCK,'exact_reference_writer')])
def test_exact_writer_contention_revokes_decision_authority(busy,reason):
    with pytest.raises(QuoteAuthorityBusy,match=reason):
        _lock_novig_inputs(connection(busy=busy),*args())


def test_changed_reference_revision_revokes_sampled_decision_and_web_uses_no_row_write_privileges():
    db = connection(revision='r2')
    assert not _lock_novig_inputs(db,*args(),confirmations=[dict(input_id='exact-input',input_revision='r1')])
    db = connection()
    assert _lock_novig_inputs(db,*args(),row_locks=False)
    assert all('FOR SHARE' not in call.args[0] for call in db.execute.call_args_list)


@pytest.mark.parametrize(('busy', 'owner'), [
    (PUBLICATION_LOCK, 'native_publication_writer'),
    (EXACT_QUOTE_LOCK, 'exact_quote_writer'),
])
def test_legacy_placed_bet_alias_check_blocks_both_native_publication_lanes(busy, owner):
    with pytest.raises(QuoteAuthorityBusy, match=owner):
        _lock_current_quote(connection(busy=busy), {}, {'book': {'venue': 'novig'}}, lock_aliases=True)
