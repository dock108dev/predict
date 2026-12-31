"""Read-only lookup of original paper evidence, including retired policies."""

import re
from datetime import date

from aiohttp import web

from app.research import availability_report, novig_paper_automation, result_scope, workspace
from app.research.workspace import SelectionError, UnknownSelection
from app.storage import paper_configuration
from app.storage.store import hashed

from . import paper_results_view
from .local_security import HEADERS, PublicRequestError
from .pipeline import serial
from .research_workspace_api import workspace_work

PAGE = 25
PERIOD = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
NUMBER = re.compile(r'[1-9][0-9]{0,17}')


def _require(query, allowed):
    if set(query) - set(allowed.split()):
        raise SelectionError('Unsupported or conflicting evidence selectors. Choose one exact target.')


def _campaign(db, q, page):
    _require(q, 'campaign ticket date page')
    campaign = db.execute("""SELECT c.id, c.payload, c.created_at, r.cutoff_at, a.archived_at
        FROM public.paper_campaign c
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=c.id
        LEFT JOIN public.paper_campaign_archive a
          ON a.campaign_id=coalesce(c.payload->>'parent_experiment_id',c.id)
        WHERE c.id=%s""", (q['campaign'],)).fetchone()
    if not campaign:
        raise UnknownSelection('This historical campaign is unavailable.')
    rows = db.execute("""SELECT d.*, grade.payload AS grade, grade.outcome_id AS graded_outcome
        FROM public.paper_first_decision d JOIN public.ev_experiment_game g ON g.id=d.game_id
        """ + result_scope.CURRENT_GRADE_JOIN + """
        WHERE d.campaign_id=%(campaign)s AND (%(ticket)s::text IS NULL OR EXISTS (
            SELECT FROM jsonb_array_elements(d.payload->'tickets') t WHERE t->>'id'=%(ticket)s))
          AND (%(date)s::date IS NULL OR ((d.target_at + interval '10 minutes') AT TIME ZONE 'America/New_York')::date=%(date)s)
        ORDER BY d.decided_at DESC,d.game_id,d.schedule_id,d.target_at
        LIMIT %(limit)s OFFSET %(skip)s""",
        dict(campaign=q['campaign'], ticket=q.get('ticket'), date=q.get('date'),
             limit=PAGE+1, skip=(page-1)*PAGE)).fetchall()
    if 'ticket' in q:
        if not rows:
            raise UnknownSelection('No such ticket in this campaign.')
        if len(rows) != 1 or page != 1:
            raise SelectionError('Ambiguous ticket. Choose an exact campaign and ticket.')
        rows[0]['result_collection'] = result_scope.describe(db, rows[0])
    tickets = [t['id'] for row in rows[:PAGE] for t in row['payload'].get('tickets', ())]
    executions = novig_paper_automation.results(db, q['campaign'], tickets,
                                                 audit=bool(campaign['archived_at'] and 'ticket' in q))
    return dict(campaign=campaign, decisions=rows[:PAGE], executions=executions, more=len(rows) > PAGE)


def _dated(db, q):
    _require(q, 'campaign run date ticket game evidence result variant definition')
    value = workspace.run_detail(db, q['run'])
    run, definition = value['run'], value['definition']
    if ('date' in q and q['date'] != run['date']
            or 'campaign' in q and definition.get('campaign_id') != q['campaign']
            or 'definition' in q and run['definition_version'] != q['definition']):
        raise UnknownSelection('This saved report does not belong to the selected history.')
    evidence = dict(report=run, policy=value['report']['policy'])
    game = q.get('game', q.get('evidence'))
    if 'game' in q and 'evidence' in q and q['game'] != q['evidence']:
        raise SelectionError('Conflicting game identifiers.')
    if 'ticket' in q:
        ticket = workspace.ticket_detail(db, q['run'], q['ticket'])
        if game and ticket['ticket']['game_id'] != game:
            raise UnknownSelection('This ticket does not belong to the selected game.')
        evidence['ticket'] = ticket
    if game:
        evidence['game'] = workspace.game_evidence(db, q['run'], game)
    if 'result' in q:
        result = paper_results_view.read(db, q['run'], variant=q.get('variant', 'best_venue'),
                                         version_id=q['result'], status_only=False)
        if not result['version'] or not result['report'] or result['version']['id'] != q['result']:
            raise UnknownSelection('This exact result version is unavailable.')
        if 'ticket' in q:
            tickets = result['report']['portfolios'][result['variant']]['tickets']
            grade = next((t for t in tickets if t['id'] == q['ticket']), None)
            if grade is None:
                raise UnknownSelection('This ticket is absent from the selected result and portfolio.')
            evidence['graded_ticket'] = grade
        evidence.update(result=result['version'], exports=result['links'])
    return evidence


def _index(db, q, page):
    """Only dates and exact offer IDs may span periods. No implicit current period."""
    _require(q, 'date offer run page')
    rows = db.execute("""
        SELECT source.kind, source.id::text, source.run_id, source.observed_at, source.offer_id,
               source.game, source.selection, source.status, a.settings->>'version' AS policy FROM (
          SELECT 'revision' AS kind, id, run_id, observed_at, offer_id,
                 original#>>'{row,game}' AS game, original#>>'{row,selection_label}' AS selection,
                 status FROM public.market_opportunity_revision
          UNION ALL
          SELECT 'observation', id, run_id, detected_at, original#>>'{row,id}',
                 original#>>'{row,game}', original#>>'{row,selection_label}', disposition
            FROM public.availability_observation WHERE original#>>'{markets,revision_id}' IS NULL
        ) source JOIN public.availability_run a ON a.id=source.run_id
        WHERE (%(date)s::date IS NULL OR (source.observed_at AT TIME ZONE 'UTC')::date=%(date)s)
          AND (%(offer)s::text IS NULL OR source.offer_id=%(offer)s)
          AND (%(run)s::uuid IS NULL OR source.run_id=%(run)s)
        ORDER BY source.observed_at DESC, source.kind, source.id DESC LIMIT %(limit)s OFFSET %(skip)s""",
        dict(date=q.get('date'), offer=q.get('offer'), run=q.get('run'),
             limit=PAGE+1, skip=(page-1)*PAGE)).fetchall()
    return dict(matches=rows[:PAGE], more=len(rows) > PAGE)


def _period(db, q, page):
    _require(q, 'run incident cut page offer')
    filters = {k: q[k] for k in ('incident', 'offer') if k in q}
    value = availability_report.read(db, run_id=q['run'], offers_only=True, page=page,
                                     opportunity_filters=filters)
    ledger = value.get('market_opportunities', {})
    if q.get('cut') and q['cut'] != ledger.get('cut'):
        raise SelectionError('This evidence cutoff expired. Request a new snapshot explicitly.')
    incidents = ledger.get('incidents', [])
    if 'incident' in q:
        incidents = [i for i in incidents if i['id'] == q['incident']]
        if not incidents:
            raise UnknownSelection('This incident is unavailable in the selected period.')
    if filters and not ledger.get('rows'):
        raise UnknownSelection('No matching offer in this period at that cutoff.')
    period = {k: value['run'][k] for k in ('id', 'started_at', 'stopped_at', 'settings')}
    data = dict(period=period, gaps=value['gaps'], incidents=incidents,
                cut=ledger.get('cut'), delivery=ledger.get('frontier'), rules=ledger.get('versions'),
                paper=value['paper'])
    if filters:
        data.update(revisions=[dict(id=r['id'], name=r['name'], observed_at=r['observed_at'])
                               for row in ledger['rows'] for r in row['revisions']
                               if r['id'] in row.get('matching_revision_ids', (r['id'],))],
                    more=ledger['has_next'])
    return data


def _detail(db, q):
    data = {}
    if 'revision' in q:
        _require(q, 'revision run offer')
        # Migration 172 can share an immutable observation with the original detection.
        source = ('admission_faults, corroboration, evidence FROM public.paper_revision_evidence' if paper_configuration.installed(db)
                  else 'original AS evidence FROM public.market_opportunity_revision')
        row = db.execute("""SELECT id::text,run_id::text,observed_at,offer_id,opportunity_id::text,
            status,closed_at,close_reason, """ + source + " WHERE id=%s", (int(q['revision']),)).fetchone()
        if not row or ('offer' in q and q['offer'] != row['offer_id']):
            raise UnknownSelection('This offer revision is unavailable.')
        data['revision'] = row
        data['attempts'] = db.execute("""SELECT id::text, detected_at, disposition
            FROM public.availability_observation
            WHERE run_id=%s AND original#>>'{markets,revision_id}'=%s ORDER BY id""",
            (row['run_id'], row['id'])).fetchall()
    else:
        _require(q, 'observation run')
        row = availability_report.detail(db, int(q['observation']))
        data['observation'] = row
    if q.get('run') and row['run_id'] != q['run']:
        raise UnknownSelection('This record belongs to a different period.')
    data['period'] = db.execute("""SELECT id::text, started_at, stopped_at, settings
        FROM public.availability_run WHERE id=%s""", (row['run_id'],)).fetchone()
    return data


def read(db, query):
    cutoff = db.execute('SELECT transaction_timestamp() AS at').fetchone()['at']
    q = dict(query)
    if not q or any(not v or len(v) > 512 for v in q.values()):
        raise SelectionError('Choose a date or provide a complete identifier.')
    if 'trade' in q:
        if 'ticket' in q or 'observation' in q:
            raise SelectionError('Choose one ticket or observation.')
        trade = q.pop('trade')
        q['observation' if NUMBER.fullmatch(trade) else 'ticket'] = trade
    if 'ticket' in q:
        # The old results page appended the ledger's display preferences to ticket permalinks.
        for key in ('trade_sport', 'trade_family', 'trade_venue', 'trade_page', 'trade_sort', 'trade_capture'):
            q.pop(key, None)
    if 'date' in q:
        try:
            if date.fromisoformat(q['date']).isoformat() != q['date']:
                raise ValueError
        except ValueError:
            raise SelectionError('Use a UTC date in YYYY-MM-DD format.') from None
    if (not re.fullmatch('[1-9][0-9]{0,6}', q.get('page', '1'))
            or any(not NUMBER.fullmatch(q[k]) for k in ('revision', 'observation') if k in q)
            or any(not workspace.HASH.fullmatch(q[k]) for k in ('campaign', 'ticket', 'result', 'cut') if k in q)
            or 'run' in q and not (PERIOD.fullmatch(q['run']) or workspace.HASH.fullmatch(q['run']))
            or 'variant' in q and q['variant'] not in paper_results_view.VARIANTS):
        raise SelectionError('Invalid evidence identifier or page. Check the original link.')
    page = int(q.get('page', '1'))
    if 'ticket' in q and not {'campaign', 'run'} & q.keys():
        matches = db.execute("""SELECT 'campaign' AS kind, campaign_id AS id
            FROM public.paper_first_decision WHERE EXISTS (
            SELECT FROM jsonb_array_elements(payload->'tickets') t WHERE t->>'id'=%s)
            UNION ALL SELECT 'run', id FROM public.research_workspace_run
            WHERE payload->'witnesses' ? %s LIMIT 2""", (q['ticket'], q['ticket'])).fetchall()
        if not matches:
            raise UnknownSelection('No such retained ticket.')
        if len(matches) > 1:
            raise SelectionError('Ambiguous ticket. Include the campaign or saved report identifier.')
        q[matches[0]['kind']] = matches[0]['id']
    if q == {'storage': '1'}:
        from app.storage.main_measurements import reviewer_storage

        value = dict(storage=reviewer_storage(db))
    elif set(q) == {'start', 'end'}:
        from app.research import paper_history

        first, stop = paper_history.dates(q['start'], q['end'], cutoff)
        periods, gaps = paper_history.coverage(db, first, stop)
        value = dict(periods=periods, gaps=gaps)
    elif workspace.HASH.fullmatch(q.get('run', '')):
        value = _dated(db, q)
    elif 'campaign' in q:
        value = _campaign(db, q, page)
    elif 'revision' in q or 'observation' in q:
        value = _detail(db, q)
    elif 'run' in q and 'date' not in q:
        value = _period(db, q, page)
    elif 'offer' in q or 'date' in q:
        value = _index(db, q, page)
    else:
        raise SelectionError('Unsupported bookmark. Provide an exact date or identifier.')
    return serial(dict(value, as_of=cutoff, selection=q, provider_requests=0, orders_submitted=0))


def mount(app):
    work = workspace_work()

    async def lookup(request):
        q = request.query
        if len(q) != len(set(q)) or 'export' in q and not workspace.HASH.fullmatch(q['export']):
            raise PublicRequestError('Choose a single saved evidence cutoff.')
        value = await work(read, {k: v for k, v in q.items() if k != 'export'})
        # Re-read on export. New grades, attempts or membership must never replace the displayed evidence.
        digest = hashed({k: v for k, v in value.items() if k != 'as_of'})
        headers = dict(HEADERS)
        if 'export' in q:
            if q['export'] != digest:
                raise PublicRequestError('This evidence changed. Read the record again before exporting.')
            headers['Content-Disposition'] = 'attachment; filename="predict-evidence.json"'
        return web.json_response(dict(value, evidence_sha256=digest), headers=headers)

    app.router.add_get('/api/paper-trading/support', lookup)
