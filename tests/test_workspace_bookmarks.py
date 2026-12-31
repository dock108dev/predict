"""Compatibility preserves exact evidence while sending general bookmarks to their task."""
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest

from app.dashboard.workspace_routes import destination


def resolve(url):
    parts = urlsplit(url)
    return destination(SimpleNamespace(path=parts.path, query=dict(parse_qsl(parts.query))))


@pytest.mark.parametrize(('old', 'current'), [
    ('/experiments', '/paper-trading'),
    ('/research?section=experiments', '/paper-trading'),
    ('/view/current/experiments.html', '/paper-trading'),
    ('/view/current/experiment-workspace.html?run=saved', '/admin?section=support&run=saved'),
    ('/experiments?view=availability&paper=1&offer=exact&panel=positive', '/paper-trading?offer=exact&panel=offers'),
    ('/experiments?view=availability&run=old&panel=positive&offer=exact',
     '/admin?section=support&run=old&offer=exact'),
    ('/research?section=experiments&campaign=old&view=trades&trade=exact',
     '/admin?section=support&campaign=old&trade=exact'),
    ('/experiments?view=revise&campaign=old', 'retired'),
    ('/experiments?view=create', 'retired'),
    ('/experiments?view=compare', 'retired'),
    ('/experiments?view=schedule', 'retired'),
    ('/experiments?view=convert-to-live', 'retired'),
    ('/experiments?run=' + 'a'*1025, 'retired'),
    ('/watchlist', '/'),
    ('/watchlist/', '/'),
    ('/watchlist?id=old-watch&view=history', '/'),
    ('/view/current/watchlist.html', '/'),
    ('/settings#execution', '/admin?section=operations'),
    ('/view/current/settings.html#collection', '/admin?section=operations'),
    ('/admin?section=usage', '/admin?section=operations#credits'),
    ('/admin?section=coverage', '/admin?section=operations#storage'),
    ('/games?view=history', '/games'),
    ('/data?view=history&sport=basketball', '/games?sport=basketball'),
    ('/games?view=history&provider=novig&original_bookmaker_id=novig&reference_scope=all', '/games'),
    ('/games?provider=novig&sort=capture_desc&sport=NBA&search=Boston', '/games?sport=NBA&search=Boston'),
    ('/games?evidence=populations&campaign=retained', '/admin?section=support&campaign=retained'),
    ('/data?view=captures', '/admin?section=sources#sources'),
    ('/admin/?section=database&schema=public&object=ev_experiment_task&rows=25',
     '/admin?schema=public&object=ev_experiment_task&rows=25&section=database'),
])
def test_general_bookmarks(old, current):
    assert resolve(old) == current


@pytest.mark.parametrize('url', [
    '/games?view=history&game=exact&market=winner',
    '/data?view=history&id=offer&pull=original&revision=frozen&game_key=provider%3Agame',
    '/games?evidence=populations&tracked_game=frozen-occurrence',
    '/admin?section=database&schema=public&object=ev_experiment_task&rows=25',
    '/admin?section=data-flow&identity=native-id&receipt=original&revision=frozen',
    '/admin?section=t-10&event_id=event&schedule_id=frozen',
])
def test_exact_current_evidence_is_not_redirected(url):
    assert resolve(url) is None


def test_exact_legacy_evidence_preserves_offer_pull_revision_and_game():
    target = resolve('/game?id=offer&offer=exact-offer&pull=original&revision=frozen&game_key=provider%3Agame'
                     '&venue=novig&game_start=2026-12-19T23%3A00%3A00Z'
                     '&upcoming_game=canonical&upcoming_start=2026-12-19T23%3A00%3A00Z'
                     '&game_filters=game_sport%3DNBA&back=%2Fsettings')
    parts = urlsplit(target)
    assert parts.path == '/data'
    query = dict(parse_qsl(parts.query))
    assert query['id'] == 'offer'
    assert query['offer'] == 'exact-offer'
    assert query['pull'] == 'original'
    assert query['revision'] == 'frozen'
    assert query['game_key'] == 'provider:game'
    assert query['game_start'] == '2026-12-19T23:00:00Z'
    assert query['upcoming_game'] == 'canonical'
    assert query['upcoming_start'] == query['game_start']
    assert query['game_filters'] == 'game_sport=NBA'
    assert query['original_bookmaker_id'] == 'novig'
    assert query['back'] == '/admin?section=operations'
