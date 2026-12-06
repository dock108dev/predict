"""Local preview HTTP routes for historical paper calculations and saved campaign views."""

import asyncio
import re
from uuid import uuid4

from aiohttp import web

from app.dashboard.local_security import HEADERS, PublicRequestError, read_json
from app.dashboard.research_workspace_api import BASE, _identity, _response, mount as mount_live, workspace_work
from app.diagnostics import failure
from app.research import mens_d1, workspace
from . import campaign_views, workspace_runs


def mount(app):
    mount_live(app)
    work = workspace_work()
    jobs = {}
    active = None

    async def index(request):
        if request.query:
            raise PublicRequestError("The research workspace takes no filters.")
        return _response(await work(workspace.index))

    async def campaign(request):
        query = request.query
        if (set(query) - {'variant', 'mode', 'export', 'comparison', 'history'} or len(query) != len(set(query))
                or query.get('export') not in (None, '1') or query.get('comparison') not in (None, '0')
                or query.get('history') not in (None, '1')):
            raise PublicRequestError('Select an experiment sizing mode and portfolio.')
        value = await work(campaign_views.view, _identity(request.match_info['campaign_id']),
                           query.get('variant'), mode=query.get('mode'), include_comparison=query.get('comparison') != '0',
                           history=query.get('history') == '1')
        name = f'predict-week-{value["config"]["start_date"]}-{value["mode"]}-{value["variant"]}.json'
        return _response(value, filename=name if query.get('export') else None)

    async def campaign_day(request):
        query = request.query
        if (set(query) - {'variant', 'export'} or len(query) != len(set(query))
                or query.get('export') not in (None, '1')):
            raise PublicRequestError('Select an experiment portfolio.')
        value = await work(campaign_views.daily, _identity(request.match_info['campaign_id']),
                           request.match_info['game_date'], query.get('variant'))
        name = f'predict-comparison-{value["date"]}-{value["variant"]}.json'
        return _response(value, filename=name if query.get('export') else None)

    async def campaign_trades(request):
        query = request.query
        if (set(query) - {'variant', 'mode', 'export', 'history'} or len(query) != len(set(query))
                or query.get('export') not in (None, '1') or query.get('history') not in (None, '1')):
            raise PublicRequestError('Select an experiment sizing mode and portfolio.')
        identity = _identity(request.match_info['campaign_id'])
        export = query.get('export') == '1'
        value = await work(campaign_views.trades, identity, query.get('variant'), mode=query.get('mode'),
                           export=export, history=query.get('history') == '1')
        return _response(value, filename=f'predict-experiment-trades-{identity[:12]}.json' if export else None)

    async def replay(request):
        nonlocal active
        if request.query:
            raise PublicRequestError("Replay options belong in the JSON body.")
        body = await read_json(request)
        fields = {"date", "definition_version"}
        if not isinstance(body, dict) or not fields <= set(body) or set(body) - fields - {"assumptions", "experiment"}:
            raise PublicRequestError("Provide the Eastern game date and experiment definition version.")
        version = body["definition_version"]
        if not isinstance(version, str) or not re.fullmatch(r"[0-9a-z-]{1,64}", version):
            raise PublicRequestError("Select an experiment definition version.")
        try:
            day = workspace.game_day(body["date"])
            values = workspace.assumptions(body.get("assumptions", {}))
            registration = workspace_runs.experiment_registration(body["experiment"]) if "experiment" in body else None
        except workspace.SelectionError as exc:
            raise PublicRequestError(str(exc)) from None
        if version == mens_d1.DAILY:
            if values or registration:
                raise PublicRequestError("Daily coverage uses the published paper policy.")
            if active and not active.done():
                current = next(reversed(jobs.values()))
                if current["date"] != day:
                    raise web.HTTPServiceUnavailable(reason="A dated replay is running.", headers={"Retry-After": "5"})
                return web.json_response(current, headers=HEADERS, status=202)
            if len(jobs) >= 8:
                del jobs[next(iter(jobs))]
            identity = uuid4().hex
            job = jobs[identity] = dict(job_id=identity, status_url=f"{BASE}/mens-d1-jobs/{identity}",
                                        date=day, state="queued")
            active = asyncio.create_task(replay_scoped(job))
            return web.json_response(job, headers=HEADERS, status=202)
        return _response(await work(workspace_runs.replay, day, version, values, registration=registration, read_only=False))

    async def replay_scoped(job):
        job["state"] = "running"
        try:
            saved = await work(workspace_runs.replay, job["date"], mens_d1.DAILY, {},
                               read_only=False, timeout=None)
        except PublicRequestError as exc:
            job.update(state="failed", reason=str(exc))
        except web.HTTPException as exc:
            job.update(state="failed", reason=exc.reason)
        except Exception as exc:
            failure(__name__, "mens_d1_scoped_replay", exc)
            job.update(state="failed", reason="The dated replay could not be saved.")
        else:
            job.update(state="succeeded", run_id=saved["run"]["id"])

    async def replay_status(request):
        value = jobs.get(request.match_info["job_id"])
        if value is None:
            raise web.HTTPNotFound(reason="This replay job is unavailable. Select the date to retry.")
        return _response(value)

    async def drain_jobs(_app):
        if active:
            await active

    app.router.add_get(BASE, index)
    app.router.add_post(BASE + "/runs", replay)
    app.router.add_get(BASE + "/mens-d1-jobs/{job_id}", replay_status)
    app.router.add_get(BASE + "/campaigns/{campaign_id}", campaign)
    app.router.add_get(BASE + "/campaigns/{campaign_id}/days/{game_date}", campaign_day)
    app.router.add_get(BASE + "/campaigns/{campaign_id}/trades", campaign_trades)
    app.on_cleanup.append(drain_jobs)
