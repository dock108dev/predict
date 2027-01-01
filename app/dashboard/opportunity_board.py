"""Opportunity board entry point and retained-capture presentation helpers."""
import argparse
import os
import socket
import stat
from aiohttp import web
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
SECOND='2a1fa76c-46a3-4fb8-9d55-403b3b5313b7'

def load_sessions():
    from app.collection.transport_session import reopen
    from app.dashboard import e6_real as historical
    from app.dashboard.e6_live import validate_saved

    first=historical.load_package()
    folder=ROOT/'evidence/e6/live-watch/sessions'/SECOND
    second=validate_saved(folder)
    return {first['session']:(first,reopen(ROOT/historical.JOURNAL)['rows']),
            second['session']:(second,reopen(folder/'observations.jsonl')['rows'])}

def present(result):
    from app.opportunities.board import display

    for c in result['candidates']:
        c['display']={k:display(c[k],4 if k in ('raw_gap','raw_combined_price') else 2) for k in ('profit','return_pct','cash','notional','fees','raw_gap','raw_combined_price')}
        for leg in c['legs']:leg['display']={k:display(leg[k],4 if k=='ask' else 2) for k in ('ask','cash','fee','notional','top_size','visible_size')}
    ev=result['ev'];ev['display']={k:display(ev[k]) for k in ('expected_payout','expected_profit','return_pct','break_even_pct')}
    ev['leg']['display']={k:display(ev['leg'][k],4 if k=='ask' else 2) for k in ('ask','cash','fee','notional','top_size','visible_size')}
    return result

def create_app(sessions=None, **kwargs):
    """Use the installed workspace for the SQL owner and the offline fixture otherwise."""
    provider = kwargs.get('current_provider')
    if getattr(provider, 'database_mode', False):
        from .workspace_app import create_app as create_workspace_app

        return create_workspace_app(provider, kwargs.get('owner'), retained_output=kwargs.get('output'))
    from .multi_game_server import create_app as preview_app

    return preview_app(sessions=sessions, **kwargs)

def main():
    p=argparse.ArgumentParser();p.add_argument('--port',type=int,default=8783)
    p.add_argument('--host', choices=('127.0.0.1',), default='127.0.0.1')
    p.add_argument('--owner-socket', type=Path)
    a=p.parse_args()
    if not 1 <= a.port <= 65535:
        p.error('Loopback port must be between 1 and 65535')
    from app.collection.runtime_client import RuntimeClient
    from app.storage.store import socket_directory

    try:
        socket_directory()
    except ValueError as exc:
        p.error(str(exc))

    # Large worktables keep many small containers alive. Repeated whole
    # heap walks paused unrelated HTTP and quote tasks for over a second
    # during board construction. Tune only this standalone web process.
    import gc

    young, middle, old = gc.get_threshold()
    if 0 < young < 16_000:
        gc.set_threshold(16_000, middle, old)
    application=create_app(current_provider=RuntimeClient())
    if a.owner_socket is None:
        web.run_app(application,host=a.host,port=a.port,access_log=None,handler_cancellation=True)
        return
    from .research_workspace_api import continuous_paper
    application.cleanup_ctx.append(continuous_paper)
    from .owner_session import OwnerSessions, remember_session, crypt
    from .prepared_views import prepared_root

    crypt()
    sessions = OwnerSessions('/run/predict-owner-auth/predict-auth', prepared_root() / 'owner-sessions.sqlite3')
    sessions.password()
    application.middlewares.insert(0, sessions.protect)
    application.on_response_prepare.append(remember_session)
    try:
        info = a.owner_socket.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('Unexpected owner proxy socket')
        a.owner_socket.unlink()
    # Make the socket private before it can accept requests. The setgid host
    # directory supplies Caddy's group without broadening its other access.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as owner:
        previous = os.umask(0o117)
        try:
            owner.bind(str(a.owner_socket))
        finally:
            os.umask(previous)
        try:
            web.run_app(application, host='127.0.0.1', port=a.port, sock=owner,
                        access_log=None, handler_cancellation=True)
        finally:
            a.owner_socket.unlink(missing_ok=True)

if __name__=='__main__':main()
