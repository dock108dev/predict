"""Browser endpoints for retained paper research and original evidence."""

import asyncio
from hashlib import sha256
import re

from aiohttp import web

from app.collection.odds_http import BudgetStop
from app.owned_work import joined_thread
from app.research import market_opportunities, paper_review
from app.research import availability_report, experiment_analytics, paper_diagnostics, verified_portfolio, verified_report, workspace
from app.storage import availability, paper_configuration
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


def mount(app):
    work = workspace_work()
    study_reads = asyncio.Semaphore(1)
    study_controls = asyncio.Semaphore(1)
    first_decision_gate = asyncio.Semaphore(1)
    analytics_gate = asyncio.Semaphore(1)
    week_report_gate = asyncio.Semaphore(1)
    execution_gate = asyncio.Semaphore(1)
    paper_connection = PaperConnectionSettings()
    app.on_cleanup.append(paper_connection.cleanup)
    dated_export = asyncio.Lock()

    def study_run(value):
        if value is not None and (not isinstance(value, str) or not re.fullmatch(
                r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value)):
            raise PublicRequestError('Choose an existing study run.')
        return value

    async def study(request):
        query = request.query
        if request.method == 'POST':
            body = await read_json(request)
            if not query and isinstance(body, dict) and isinstance(body.get('rule_id'), str):
                action = body.get('action')
                if action == 'start_reviewer' and set(body) == {'action','expected_run','rule_id'}:
                    return _response(await work(availability.control, action, study_run(body['expected_run']),
                        body['rule_id'], read_only=False, lane=study_controls))
                if (action in ('preview_rules','apply_rules') and
                        set(body) == {'action','expected_run','rule_id','rules'}):
                    return _response(await work(paper_configuration.change, action, study_run(body['expected_run']),
                        body['rule_id'], body['rules'], read_only=action=='preview_rules',
                        lane=study_reads if action=='preview_rules' else study_controls))
            if (query or not isinstance(body, dict) or set(body) != {'action','expected_run'}
                    or body['action'] not in ('start','stop','start_paper','start_main','start_markets')):
                raise PublicRequestError('Choose Start or Stop for this study.')
            return _response(await work(availability.control, body['action'], study_run(body['expected_run']),
                                        read_only=False, lane=study_controls))
        if 'measured_game' in query:
            game = query['measured_game']
            if len(query) != 2 or not query.get('run') or not 0 < len(game) <= 512 or game == '*':
                raise PublicRequestError('Choose a game in a saved study.')
            value = await work(availability_report.measured_game, study_run(query['run']), game, lane=study_reads)
            return _response(value)
        if 'snapshot' in query:
            if (len(query) != 2 + ('cut' in query) or query['snapshot'] != '1' or not query.get('run')
                    or ('cut' in query and not workspace.HASH.fullmatch(query['cut']))):
                raise PublicRequestError('Choose a complete study to export.')
            result = await work(availability_report.snapshot, study_run(query['run']), cut=query.get('cut'), lane=study_reads)
            return web.Response(body=result, content_type='application/zip', headers={**HEADERS,
                'Content-Disposition':'attachment; filename="predict-paper.zip"'})
        if 'opportunities' in query:
            if (len(query)!=len(set(query)) or set(query)-paper_review.FILTERS-{'run','opportunities','page','cut','export','compact'}
                    or query.get('compact') not in (None,'1')
                    or query.get('export') not in (None,'1') or 'export' in query and 'cut' not in query
                    or query['opportunities'] != '1' or query.get('gap') not in (None, 'range')
                    or not query.get('run') and ('compact' not in query or 'export' in query)
                    or not 0 < len(query.get('game','*')) <= 512
                    or query.get('venue') not in (None, *availability.VENUES)
                    or len(query.get('search','')) > 200 or len(query.get('outcome','')) > 60
                    or not re.fullmatch(r'[1-9][0-9]{0,8}', query.get('page','1'))
                    or ('cut' in query and not workspace.HASH.fullmatch(query['cut']))):
                raise PublicRequestError('Choose valid opportunity filters.')
            filters = {key:query[key] for key in paper_review.FILTERS if key in query}
            try:
                paper_review.validate(filters)
            except workspace.SelectionError as error:
                raise PublicRequestError(str(error)) from None
            if 'export' in query:
                value = await work(market_opportunities.scoped_csv, study_run(query['run']), query['cut'],
                                   filters, lane=study_reads)
                return web.Response(text=value, content_type='text/csv', headers={**HEADERS,
                    'Content-Disposition':'attachment; filename="predict-opportunities.csv"'})
            value = await work(availability_report.read, run_id=study_run(query.get('run')),
                page=int(query.get('page','1')), lane=study_reads,
                opportunity_filters=filters, offers_only='compact' in query)
            if 'cut' in query and query['cut'] != value.get('market_opportunities',{}).get('cut'):
                value['cut_changed'] = True
            return _response(value)
        if len(query)==1 and query.get('compact')=='1':
            return _response(await work(availability_report.read, offers_only=True, lane=study_reads))
        filters = {key:query[key] for key in ('venue','disposition','verification','search','paper_status','paper_outcome','sort','portfolio','cohort','band') if key in query}
        page = query.get('page','1')
        through = query.get('through')
        history = query.get('history')
        if (len(query)!=len(set(query)) or set(query)-set(filters)-{'run','page','through','export','history'}
                or history is not None and (not workspace.HASH.fullmatch(history) or 'export' in query
                                            or not query.get('run') or not through)
                or query.get('venue') not in (None,*availability.VENUES)
                or query.get('disposition') not in (None,*availability_report.DISPOSITIONS)
                or ('cohort' in query) != ('band' in query)
                or query.get('cohort') not in (None,*verified_portfolio.DIMENSIONS)
                or not 0 < len(query.get('band','*')) <= 200
                or query.get('sort') not in (None,*verified_portfolio.SORTS)
                or 'portfolio' in query and ('export' not in query or query['portfolio'] not in ('active','settled'))
                or query.get('paper_outcome') not in (None,*paper_diagnostics.OUTCOMES)
                or query.get('paper_status') not in (None,*verified_report.STATUSES)
                or query.get('verification') not in (None,*availability_report.VERIFICATIONS)
                or len(query.get('search','')) > 200 or query.get('export') not in (None,'1')
                or not re.fullmatch(r'[1-9][0-9]{0,8}',page)
                or through is not None and not re.fullmatch(r'[1-9][0-9]{0,17}',through)):
            raise PublicRequestError('Choose valid observation filters.')
        export = 'export' in query
        value = await work(availability_report.read, run_id=study_run(query.get('run')), page=int(page),
                           filters=filters, export=export, through=int(through) if through else None, history_key=history,
                           lane=study_reads)
        if export:
            return web.Response(body=value, content_type='text/csv', charset='utf-8', headers={**HEADERS,
                'Content-Disposition':'attachment; filename="predict-availability.csv"'})
        return _response(value)

    async def observation(request):
        identity = request.match_info['observation_id']
        if request.query or not re.fullmatch(r'[1-9][0-9]{0,17}',identity):
            raise PublicRequestError('Choose one study observation.')
        return _response(await work(availability_report.detail, int(identity)))

    async def campaigns(request):
        if request.query:
            raise PublicRequestError('Campaign options belong in the JSON body.')
        if request.method == 'POST':
            body = await read_json(request)
            return _response(await work(paper_campaigns.create_live, body, read_only=False))
        return _response(await work(paper_campaigns.discovery))

    def ledger(db, identity, *, landing, **options):
        value = paper_ledger.read_paper_trades(db, identity, **options)
        if landing and value.get("campaign"):
            latest = db.execute(
                "SELECT settings->>'paper_policy' AS policy FROM public.availability_run ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            if latest and latest["policy"] == availability_report.MAIN_POLICY:
                value["decision_run"] = True
        return value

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
        identity = _identity(query['campaign']) if 'campaign' in query else None
        value = await work(ledger, identity, landing=not query, page=int(page), timeout=5,
                           filters={key: query[key].strip() for key in filter_fields & set(query)},
                           oldest=query.get('sort') == 'oldest')
        filename = f'predict-paper-trades-page-{page}.json' if query.get('export') == '1' else None
        return _response(value, filename=filename)

    async def retire_campaign(request):
        if request.query:
            raise PublicRequestError('A retirement cutoff belongs in the JSON body.')
        value = await work(paper_campaigns.retire, _identity(request.match_info['campaign_id']),
                           await read_json(request), read_only=False)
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

    async def novig_week(request):
        if request.method == 'GET':
            query = request.query
            if set(query) - {'campaign'} or len(query) != len(set(query)):
                raise PublicRequestError('Choose a saved Novig Paper run.')
            campaign_id = _identity(query['campaign']) if 'campaign' in query else None
            return _response(await work(paper_campaigns.novig_week_status, campaign_id))
        if request.query:
            raise PublicRequestError('The Novig paper week uses its saved strategy.')
        if await read_json(request) != {}:
            raise PublicRequestError('The Novig paper week uses its saved strategy.')
        return _response(await work(paper_campaigns.activate_novig_week, read_only=False))

    async def restart_novig_week(request):
        body = await read_json(request)
        if request.query or not isinstance(body, dict) or set(body) != {'campaign'} or not isinstance(body['campaign'], str):
            raise PublicRequestError('Choose the current Novig Paper run to start fresh.')
        return _response(await work(paper_campaigns.restart_novig_week, _identity(body['campaign']), read_only=False))

    async def novig_report(request):
        query = request.query
        if (set(query) - {'campaign', 'export'} or len(query) != len(set(query))
                or query.get('export') not in (None, '1')):
            raise PublicRequestError('Open the saved Novig week report or export its evidence.')
        campaign_id = _identity(query['campaign']) if 'campaign' in query else None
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

    async def convert_to_live(request):
        from app.research import execution_framework

        if request.query:
            raise PublicRequestError('Choose execution settings in the form.')
        campaign_id = _identity(request.match_info['campaign_id'])
        try:
            if request.method == 'GET':
                value = await work(execution_framework.preview, campaign_id)
            else:
                body = await read_json(request)
                if body == {"action": "verify_mock"}:
                    async with execution_gate:
                        value = await joined_thread(__name__, "execution_mock_after_cancellation",
                                                    execution_framework.verify_mock, connect, campaign_id)
                elif isinstance(body, dict) and not set(body) - {"risk"}:
                    value = await work(execution_framework.save_preview, campaign_id, body.get("risk"),
                                       read_only=False)
                else:
                    raise PublicRequestError('Choose valid execution settings.')
        except KeyError:
            raise web.HTTPNotFound(reason='Select a saved source experiment.') from None
        except ValueError as exc:
            raise PublicRequestError(str(exc)) from None
        return _response(value)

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
        if request.query or body not in ({"action": "activate"}, {"action": "stop"}):
            raise PublicRequestError('Choose Activate or Stop for the Win $25 campaign.')
        try:
            value = await work(automation.change_control, body['action'], read_only=False)
        except (OSError, ValueError) as exc:
            message = str(exc) if str(exc).startswith(('The ', 'Novig Paper is stopped')) else (
                'Check the server-side Novig Paper connection before activation.')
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

    async def compare_experiments(request):
        query = request.query
        if len(query) != 2 or set(query) != {'left', 'right'}:
            raise PublicRequestError('Select two experiments to compare.')
        left, right = _identity(query['left']), _identity(query['right'])
        if left == right:
            raise PublicRequestError('Select two different experiments to compare.')
        return _response(await work(experiment_analytics.compare, left, right, timeout=12, lane=analytics_gate))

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
    app.router.add_post(BASE + '/availability', study)
    app.router.add_get(BASE + '/availability/{observation_id}', observation)
    app.router.add_get(BASE + '/campaigns', campaigns)
    app.router.add_get(BASE + '/paper-trades', paper_trades)
    app.router.add_post(BASE + '/campaigns', campaigns)
    app.router.add_post(BASE + '/campaigns/{campaign_id}/retire', retire_campaign)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/capture-health', campaign_capture_health)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/first-decisions', campaign_first_decisions)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/analytics', campaign_analytics)
    app.router.add_get(BASE + '/novig-week', novig_week)
    app.router.add_post(BASE + '/novig-week', novig_week)
    app.router.add_post(BASE + '/novig-week/restart', restart_novig_week)
    app.router.add_get(BASE + '/novig-week/report', novig_report)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/price-audit/{ticket_id}', price_audit)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/price-audit/{ticket_id}/screenshot', price_audit_screenshot)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/convert-to-live', convert_to_live)
    app.router.add_post(BASE + '/campaigns/{campaign_id}/convert-to-live', convert_to_live)
    app.router.add_get(BASE + '/execution', execution_settings, allow_head=False)
    app.router.add_post(BASE + '/execution/paper/recheck', recheck_paper)
    app.router.add_post(BASE + '/execution/paper/control', novig_paper_control)
    app.router.add_get(BASE + '/campaigns/{campaign_id}/novig-paper/{ticket_id}', novig_paper_result)
    app.router.add_get(BASE + '/experiment-comparison', compare_experiments)
    app.router.add_get(BASE + "/result-evidence/{result_id}", result_evidence)
    app.router.add_get(BASE + "/runs/{run_id}", run)
    app.router.add_get(BASE + "/runs/{run_id}/official-shadow/{game_id}", official_shadow)
    app.router.add_get(BASE + "/runs/{run_id}/results", results)
    app.router.add_get(BASE + "/runs/{run_id}/offers", offers, allow_head=False)
    app.router.add_get(BASE + "/runs/{run_id}/tickets/{ticket_id}", ticket)
    app.router.add_get(BASE + "/runs/{run_id}/evidence/{game_id}", evidence)
