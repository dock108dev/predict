"""Read the committed T−10 trail without touching acquisition."""

from aiohttp import web

from app.owned_work import joined_thread
from app.storage.store import connect, exact_time, stamp
from .local_security import HEADERS, PublicRequestError
from .pipeline import serial


LIMIT = 100
FILTERS = {
    "event_id": "g.source_event_id",
    "campaign_id": "t.campaign_id",
    "game_id": "t.game_id",
    "schedule_id": "t.schedule_id",
    "target_at": "t.target_at",
}


def _filters(query):
    if (set(query) - FILTERS.keys() or any(not value or len(value) > 256 for value in query.values())
            or "event_id" in query and "game_id" in query):
        raise PublicRequestError("Choose a valid T−10 game or decision.")
    selected = dict(query)
    if "target_at" in selected:
        try:
            exact_time(selected["target_at"])
            selected["target_at"] = stamp(selected["target_at"])
        except (ValueError, ArithmeticError):
            raise PublicRequestError("Choose a valid T−10 target with a time zone.") from None
    return selected


def read(db, query):
    conditions = [FILTERS[name] + "=%s" for name in query]
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    rows = db.execute(
        """SELECT t.campaign_id,t.game_id,t.schedule_id,t.target_at,
                   g.source_event_id,g.event->>'title' title,g.event->>'league' league,
                   t.sportsbook_received_at,t.sportsbook_written_at,t.working_disposition,
                   t.venue,t.market_id,t.request_market_id,t.request_selected_at,t.request_started_at,
                   t.response_at,t.http_status,t.valid_until,t.not_started_reason,t.match_status,
                   t.offer_revision,t.offer_committed_at,t.decision_read_at,t.decision_committed_at,
                   t.posted_odds,t.confirmation_state,t.skip_reason,t.missing_stage,t.book_attempts
            FROM public.paper_t10_trail t JOIN public.ev_experiment_game g ON g.id=t.game_id"""
        + where
        + """ ORDER BY t.target_at DESC,t.campaign_id,t.game_id,t.schedule_id LIMIT %s""",
        (*query.values(), LIMIT + 1),
    ).fetchall()
    return dict(rows=rows[:LIMIT], truncated=len(rows) > LIMIT, provider_requests=0)


def mount(app):
    async def trail(request):
        query = _filters(request.query)

        def read_only():
            with connect() as db, db.transaction():
                db.execute("SET TRANSACTION READ ONLY")
                db.execute("SET LOCAL statement_timeout='5s'")
                return read(db, query)

        value = await joined_thread(__name__, "paper_t10_read_after_cancellation", read_only)
        return web.json_response(serial(value), headers=HEADERS)

    app.router.add_get("/api/admin/t-10", trail)
