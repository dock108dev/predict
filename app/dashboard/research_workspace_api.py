"""Browser endpoints for retained paper research and original evidence."""

import asyncio
from hashlib import sha256
import re

from aiohttp import web

from app.collection.odds_http import BudgetStop
from app.diagnostics import failure
from app.owned_work import joined_thread
from app.research import paper_review
from app.research import availability_report, experiment_analytics, verified_portfolio, workspace
from app.storage import availability, paper_configuration, paper_control
from app.research import novig_week_report, paper_campaigns, paper_capture_health, paper_ledger
from app.storage.store import connect, encoded
from . import paper_results_view
from .local_security import HEADERS, PublicRequestError, read_json
from .paper_connection_settings import PaperConnectionSettings

BASE = "/api/research/workspace"


def _response(value, *, filename=None):
    headers = dict(HEADERS)
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return web.Response(body=encoded(value), content_type="application/json", headers=headers)


def _identity(value):
    if not workspace.HASH.fullmatch(value):
        raise PublicRequestError("Select a saved research identity.")
    return value


def workspace_work():
    gate = asyncio.Semaphore(2)

    async def work(fn, *args, read_only=True, timeout=45, lane=gate, **kwargs):
        def operation():
            with connect() as db:
                db.execute("SET statement_timeout='10s'")
                if not read_only:
                    return fn(db, *args, **kwargs)
                with db.transaction():
                    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    return fn(db, *args, **kwargs)

        try:
            async with asyncio.timeout(timeout), lane:
                return await joined_thread(__name__, "research_workspace_after_cancellation", operation)
        except workspace.UnknownSelection as exc:
            raise web.HTTPNotFound(reason=str(exc)) from None
        except workspace.SelectionError as exc:
            raise PublicRequestError(str(exc)) from None
        except BudgetStop:
            raise web.HTTPServiceUnavailable(reason="Research storage has insufficient free disk for this operation.") from None
        except TimeoutError:
            raise web.HTTPServiceUnavailable(reason="The research workspace is busy. Retry shortly.",
                                             headers={"Retry-After": "1"}) from None

    return work


async def continuous_paper(app):
    """Use the installed web role. No browser, extra collector or paid work here."""
    work = workspace_work()

    async def monitor():
        while True:
            try:
                await work(paper_control.ensure_running, read_only=False)
            except Exception as exc:
                failure(__name__, 'paper_reconciliation', exc)
            await asyncio.sleep(30)

    async with asyncio.TaskGroup() as tasks:
        task = tasks.create_task(monitor())
        try:
            yield
        finally:
            task.cancel()


def mount(app):
    work = workspace_work()
    study_reads = asyncio.Semaphore(1)
    study_controls = asyncio.Semaphore(1)
    first_decision_gate = asyncio.Semaphore(1)
    analytics_gate = asyncio.Semaphore(1)
    week_report_gate = asyncio.Semaphore(1)
    paper_connection = PaperConnectionSettings()
    app.on_cleanup.append(paper_connection.cleanup)
    dated_export = asyncio.Lock()

    def study_run(value):
        if value is not None and (not isinstance(value, str) or not re.fullmatch(
                r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value)):
            raise PublicRequestError('Choose an existing study run.')
        return value

    controls = '/api/admin/paper-trading'

    async def owner_state(request):
        if request.query:
            raise PublicRequestError('Paper controls take no filters.')
        if request.method == 'GET':
            return _response(await work(paper_control.read, lane=study_controls))
        body = await read_json(request)
        if isinstance(body, dict) and 'expected_run' in body:
            action = body.get('action')
            if (request.path == controls) != (action in ('stop', 'enable')):
                raise PublicRequestError('Use Admin preferences for Paper Trading controls.')
            expected = study_run(body['expected_run'])
            if action == 'stop' and set(body) == {'action', 'expected_run'}:
                return _response(await work(paper_control.command, action, expected,
                                            read_only=False, lane=study_controls))
            version = body.get('rule_id')
            if isinstance(version, str) and re.fullmatch(r'[0-9]{1,19}', version):
                if action == 'enable' and set(body) == {'action', 'expected_run', 'rule_id'}:
                    return _response(await work(paper_control.command, action, expected, version,
                                                read_only=False, lane=study_controls))
                if (action in ('preview_rules', 'apply_rules') and
                        set(body) == {'action', 'expected_run', 'rule_id', 'rules'}):
                    preview = action == 'preview_rules'
                    return _response(await work(paper_configuration.change, action, expected,
                        version, body['rules'], read_only=preview,
                        lane=study_reads if preview else study_controls))
        raise PublicRequestError('Refresh Paper Trading before changing controls.')

    async def history(request):
        from app.research import paper_history

        query = request.query
        panel = query.get('panel', 'offers')
        offers = panel in ('offers', 'audit')
        filters = (paper_review.FILTERS - {'since', 'until'} if offers else
                   {'game', 'search', 'venue'} if panel == 'decisions' else
                   {'game', 'search', 'venue', 'cohort', 'band', 'sort', 'portfolio'})
        export = 'export' in query
        if (not offers and panel not in ('decisions', 'trades', 'results')
                or len(query) != len(set(query))
                or set(query) - filters - {'start', 'end', 'panel', 'page', 'cut', 'export', 'locate'}
                or 'locate' in query and (export or not re.fullmatch(r'[1-9][0-9]{0,17}', query['locate']))
                or ('cut' in query and not workspace.HASH.fullmatch(query['cut']))
                or export and (query['export'] != '1' or 'cut' not in query)
                or not re.fullmatch(r'[1-9][0-9]{0,8}', query.get('page', '1'))
                or any(not 0 < len(query[key]) <= 512 for key in filters & set(query))
                or len(query.get('search', '')) > 200
                or query.get('venue') not in (None, *availability.VENUES)
                or query.get('gap') not in (None, 'range')
                or query.get('portfolio') not in (None, 'active', 'settled', 'comparable')
                or query.get('portfolio') == 'comparable' and panel != 'results'
                or 'portfolio' in query and not export
                or ('cohort' in query) != ('band' in query)
                or query.get('cohort') not in (None, *verified_portfolio.DIMENSIONS)
                or not offers and query.get('sort') not in (None, *verified_portfolio.SORTS)):
            raise PublicRequestError('Choose valid Paper Trading filters.')
        scope = {key: query[key] for key in filters & set(query)}
        if offers:
            try:
                paper_review.validate(scope)
            except workspace.SelectionError as exc:
                raise PublicRequestError(str(exc)) from None
        result = await work(paper_history.read, start=query.get('start'), end=query.get('end'),
                            cut=query.get('cut'), page=int(query.get('page','1')),
                            filters=scope, panel=panel, locate=query.get('locate'),
                            export=export, lane=study_reads)
        if export:
            return web.Response(body=result, content_type='text/csv', charset='utf-8',
                headers={**HEADERS, 'Content-Disposition':f'attachment; filename="paper-{panel}.csv"'})
        return _response(result)

    app.router.add_get('/api/paper-trading/state', owner_state, allow_head=False)
    app.router.add_post('/api/paper-trading/state', owner_state)
    app.router.add_post(controls, owner_state)
    app.router.add_get('/api/paper-trading/history', history)

    async def study(request):
        query = request.query
        if not query.get('run'):
            raise PublicRequestError('Select exact archived evidence in Support.')
        if len(query) != len(set(query)):
            raise PublicRequestError('Choose one archived period.')
        if 'snapshot' in query:
            if (len(query) != 2 + ('cut' in query) or query['snapshot'] != '1' or not query.get('run')
                    or ('cut' in query and not workspace.HASH.fullmatch(query['cut']))):
                raise PublicRequestError('Choose a complete study to export.')
            result = await work(availability_report.snapshot, study_run(query['run']), cut=query.get('cut'), lane=study_reads)
            return web.Response(body=result, content_type='application/zip', headers={**HEADERS,
                'Content-Disposition':'attachment; filename="predict-paper.zip"'})
        if set(query) != {'run', 'export'} or query['export'] != '1':
            raise PublicRequestError('Choose an exact period export in Support.')
        value = await work(availability_report.read, run_id=study_run(query['run']), export=True, lane=study_reads)
        return web.Response(body=value, content_type='text/csv', charset='utf-8', headers={**HEADERS,
            'Content-Disposition':'attachment; filename="predict-availability.csv"'})

    async def paper_trades(request):
        query = request.query
        page = query.get('page', '1')
        filter_fields = {'search', 'league', 'venue', 'family', 'trade'}
        if (set(query) - {'campaign', 'page', 'sort', 'export'} - filter_fields
                or len(query) != len(set(query)) or not re.fullmatch(r'[1-9][0-9]{0,3}', page)
                or query.get('sort', 'newest') not in ('newest', 'oldest')
                or query.get('export', '0') not in ('0', '1')
                or any(len(query[key]) > 200 for key in filter_fields & set(query))):
            raise PublicRequestError('Choose valid paper trade filters.')
        if 'campaign' not in query:
            raise PublicRequestError('Choose the exact campaign in Support.')
        value = await work(paper_ledger.read_paper_trades, _identity(query['campaign']), page=int(page), timeout=5,
                           filters={key: query[key].strip() for key in filter_fields & set(query)},
                           oldest=query.get('sort') == 'oldest')
        filename = f'predict-paper-trades-page-{page}.json' if query.get('export') == '1' else None
        return _response(value, filename=filename)

    async def retire_campaign(request):
        payload = await read_json(request)
        if request.query or payload != {'cutoff_at': None}:
            raise PublicRequestError('Only an immediate stop is available.')
        value = await work(paper_campaigns.retire, _identity(request.match_info['campaign_id']),
                           payload, read_only=False)
        return _response(value)

    async def campaign_capture_health(request):
        query = request.query
        hours = query.get('hours', '24')
        if set(query) - {'hours'} or len(query) != len(set(query)) or hours not in ('24', '168'):
            raise PublicRequestError('Choose a 24-hour or 7-day capture window.')
        value = await work(paper_capture_health.read, _identity(request.match_info['campaign_id']), int(hours))
        return _response(value)

    async def campaign_first_decisions(request):
        query = request.query
        if set(query) - {'date'} or len(query) != len(set(query)):
            raise PublicRequestError('Choose a single game date.')
        value = await work(paper_ledger.read_first_decisions, _identity(request.match_info['campaign_id']),
                           day=query.get('date'), timeout=5, lane=first_decision_gate)
        return _response(value)

    async def campaign_analytics(request):
        query = request.query
        if query and (len(query) != 1 or query.get('export') != '1'):
            raise PublicRequestError('Select a retained experiment or export its analysis.')
        identity = _identity(request.match_info['campaign_id'])
        value = await work(experiment_analytics.read, identity, timeout=12, lane=analytics_gate)
        return _response(value, filename=f'predict-analysis-{identity[:12]}.json' if query else None)

    async def novig_report(request):
        query = request.query
        if ('campaign' not in query or set(query) - {'campaign', 'export'} or len(query) != len(set(query))
                or query.get('export') not in (None, '1')):
            raise PublicRequestError('Open the saved Novig week report or export its evidence.')
        campaign_id = _identity(query['campaign'])
        export = query.get('export') == '1'
        value = await work(novig_week_report.read, campaign_id=campaign_id, export=export, timeout=8, lane=week_report_gate)
        return _response(value, filename=f"predict-novig-week-{value['campaign_id'][:12]}.json" if export and value.get('campaign_id')
                         else 'predict-novig-week-report.json' if export else None)

    async def price_audit(request):
        from app.research.paper_price_audit import read_audit

        if request.query:
            raise PublicRequestError('Select a saved decision to inspect.')
        campaign_id = _identity(request.match_info['campaign_id'])
        ticket_id = _identity(request.match_info['ticket_id'])
        return _response({"audit": await work(read_audit, campaign_id, ticket_id)})

    async def price_audit_screenshot(request):
        from app.research.paper_price_audit import read_screenshot

        if request.query:
            raise PublicRequestError('Select a saved decision screenshot.')
        campaign_id = _identity(request.match_info['campaign_id'])
        ticket_id = _identity(request.match_info['ticket_id'])
        saved = await work(read_screenshot, campaign_id, ticket_id)
        if not saved or saved[0] not in {'image/png', 'image/jpeg', 'image/webp'}:
            raise web.HTTPNotFound(reason='No saved screenshot for this decision.')
        mime, body = saved
        return web.Response(body=body, content_type=mime, headers=HEADERS)

    async def execution_settings(request):
        from app.research import execution_framework

        if request.query:
            raise PublicRequestError('Execution settings take no filters.')
        value = await work(execution_framework.settings)
        value['paper_connection'] = paper_connection.saved(value['paper_connection'])
        return _response(value)

    async def novig_paper_control(request):
        from app.research import novig_paper_automation as automation

        body = await read_json(request)
        if request.query or body != {"action": "stop"}:
            raise PublicRequestError('Only Stop is available for existing Novig Paper orders.')
        try:
            value = await work(automation.change_control, body['action'], read_only=False)
        except (OSError, ValueError) as exc:
            message = str(exc) if str(exc).startswith(('The ', 'Novig Paper is stopped')) else (
                'Stop unconfirmed. Check Novig Paper status before trying again.')
            raise PublicRequestError(message) from None
        return _response(dict(paper_automation=value))

    async def novig_paper_result(request):
        from app.research import novig_paper_automation as automation

        if request.query and (len(request.query) != 1 or request.query.get('export') != '1'):
            raise PublicRequestError('Select a saved Novig Paper attempt.')
        campaign_id = _identity(request.match_info['campaign_id'])
        ticket_id = _identity(request.match_info['ticket_id'])
        value = await work(automation.read_result, campaign_id, ticket_id, timeout=5)
        return _response(value, filename=f'predict-novig-paper-{ticket_id[:12]}.json' if request.query else None)

    async def recheck_paper(request):
        from app.research import execution_framework

        if request.query or await read_json(request) != {}:
            raise PublicRequestError('Paper recheck takes no options.')

        async def read_status():
            value = await work(execution_framework.settings)
            return value['paper_connection']

        return _response(dict(paper_connection=await paper_connection.recheck(read_status)))

    async def run(request):
        query = dict(request.query)
        if query not in ({}, {"export": "1"}):
            raise PublicRequestError("Invalid saved run view.")
        identity = _identity(request.match_info["run_id"])
        value = await work(workspace.run_detail, identity, export=bool(query))
        return _response(value, filename=f'predict-research-{value["run"]["date"]}-{identity[:12]}.json' if query else None)

    async def official_shadow(request):
        if request.query:
            raise PublicRequestError("Invalid official shadow export.")
        run_id = _identity(request.match_info["run_id"])
        game_id = _identity(request.match_info["game_id"])
        value = await work(workspace.official_shadow_export, run_id, game_id)
        return _response(value, filename=f"predict-shadow-{run_id[:12]}-{game_id[:12]}.json")

    async def results(request):
        query = request.query
        variant = query.get("variant", "best_venue")
        export = query.get("export")
        status = query.get("status")
        if (set(query) - {"variant", "version", "export", "status"} or len(query) != len(set(query))
                or variant not in paper_results_view.VARIANTS
                or export is not None and export not in paper_results_view.EXPORTS
                or status is not None and (status != "1" or export)):
            raise PublicRequestError("Select a valid paper results view.")
        run_id = _identity(request.match_info["run_id"])
        version_id = _identity(query["version"]) if "version" in query else None
        value = await work(paper_results_view.read, run_id, variant=variant,
                           version_id=version_id, status_only=status == "1")
        if export is None:
            return _response(value)
        if not value["report"]:
            raise web.HTTPConflict(reason="This run has no saved result to export.")
        name = f'predict-paper-{value["date"]}-{variant}-{value["version"]["id"][:12]}-{export}.json'
        return _response(paper_results_view.export(value, export), filename=name)

    async def result_evidence(request):
        if request.query:
            raise PublicRequestError("The original result receipt takes no filters.")
        identity = _identity(request.match_info["result_id"])
        digest, body = await work(paper_results_view.original_result, identity)
        return web.Response(body=body, content_type="application/json", headers={**HEADERS,
            "Content-Disposition": f'attachment; filename="predict-original-{digest}.json"'})

    async def offers(request):
        if request.query:
            raise PublicRequestError("The saved offer export takes no filters.")
        identity = _identity(request.match_info["run_id"])
        fields, games, selected = await work(workspace.offer_export_plan, identity)
        scope = fields.get("scope", "mens-d1")
        filename = f'predict-{scope}-offers-{fields["date"]}-{identity[:12]}.json'
        response = web.StreamResponse(headers={**HEADERS, "Content-Type": "application/json",
            "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store, no-transform"})
        before = {key:value for key, value in fields.items() if key < "games"}
        after = {key:value for key, value in fields.items() if key > "games"}
        prefix = encoded(before)[:-1] + b',"games":['
        suffix = b'],' + encoded(after)[1:]
        digest = sha256(prefix)
        await response.prepare(request)
        try:
            await response.write(prefix)
            for position, game in enumerate(games):
                async with dated_export:
                    value = await work(workspace.offer_export_game, game, fields["minimum_ev"], selected,
                                       sizing=fields.get("sizing"), timeout=None)
                body = (b"," if position else b"") + encoded(value)
                digest.update(body)
                await response.write(body)
            # Keep the canonical digest independent of transport and append it only after all games.
            digest.update(suffix)
            await response.write(suffix[:-1] + b',"evidence_sha256":' + encoded(digest.hexdigest()) + b"}")
            await response.write_eof()
        except BaseException:
            if request.transport is not None:
                request.transport.close()
            raise
        return response

    async def ticket(request):
        if request.query:
            raise PublicRequestError("The saved ticket takes no filters.")
        identity = _identity(request.match_info["run_id"])
        return _response(await work(workspace.ticket_detail, identity, _identity(request.match_info["ticket_id"])))

    async def evidence(request):
        query = dict(request.query)
        if query not in ({}, {"export": "1"}, {"raw": "1"}):
            raise PublicRequestError("Invalid research evidence view.")
        identity = _identity(request.match_info["run_id"])
        game = _identity(request.match_info["game_id"])
        if "raw" in query:
            digest, body = await work(workspace.raw_response, identity, game)
            return web.Response(body=body, content_type="application/json", headers={**HEADERS,
                "Content-Disposition": f'attachment; filename="predict-original-{digest}.json"'})
        value = await work(workspace.game_evidence, identity, game, export=bool(query))
        return _response(value, filename=f"predict-checkpoint-{game[:12]}.json" if query else None)

    app.router.add_get(BASE + '/availability', study)
    app.router.add_get(BASE + '/paper-trades', paper_trades)
    app.router.add_post(BASE + '/campaigns/{campaign_id}/retire', retire_campaign)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/capture-health', campaign_capture_health)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/first-decisions', campaign_first_decisions)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/analytics', campaign_analytics)
    app.router.add_get(BASE + '/novig-week/report', novig_report)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/price-audit/{ticket_id}', price_audit)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/price-audit/{ticket_id}/screenshot', price_audit_screenshot)
    app.router.add_get(BASE + '/execution', execution_settings, allow_head=False)
    app.router.add_post(BASE + '/execution/paper/recheck', recheck_paper)
    app.router.add_post(BASE + '/execution/paper/control', novig_paper_control)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/novig-paper/{ticket_id}', novig_paper_result)
    app.router.add_get(BASE + "/result-evidence/{result_id}", result_evidence)
    app.router.add_get(BASE + "/runs/{run_id}", run)
    app.router.add_get(BASE + "/runs/{run_id}/official-shadow/{game_id}", official_shadow)
    app.router.add_get(BASE + "/runs/{run_id}/results", results)
    app.router.add_get(BASE + "/runs/{run_id}/offers", offers, allow_head=False)
    app.router.add_get(BASE + "/runs/{run_id}/tickets/{ticket_id}", ticket)
    app.router.add_get(BASE + "/runs/{run_id}/evidence/{game_id}", evidence)
