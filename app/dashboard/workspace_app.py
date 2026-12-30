"""The installed Predict application and its retained-evidence routes."""

from pathlib import Path

from aiohttp import web

from . import (
    activity_mode_api,
    admin_database,
    current_pregame_api,
    novig_verify,
    paper_t10_api,
    raw_price_api,
    receipt_audit_api,
    replay_api,
    research_api,
    snapshot_api,
    workspace_routes,
    workspace_sessions,
)
from .local_security import IMPORT_BODY_LIMIT
from .prepared_views import PreparedViews
from .request_guard import dashboard_guard
from .workspace_collection import mount as mount_collection

ROOT = Path(__file__).parent
ASSETS = ROOT / 'opportunity_static/current'
# Only these modules and styles are part of the installed pages' import graph.
# Legacy fixture renderers remain available to their offline harnesses.
WORKSPACE_ASSETS = frozenset("""
    admin-database.css admin-database.js admin-database-page.js barlow-semi-condensed-600.ttf
    administration.css administration.js availability.js paper-review.js main-first.js market-opportunities.js paper-live.js verified-paper.js paper-portfolio.js sportsbook-close.js
    board-client.js board-contract.js board-elements.js board-read.js board-values.js
    comparison-board.js dashboard-committed.js dashboard-delivery.js dashboard-eligibility.js
    dashboard-page.js dashboard-pairs.js dashboard-position.js
    dashboard-price-evidence.js dashboard-verification.js dashboard-win-target.js
    dashboard.css dashboard.js data-browser.css data-captures.js
    data-evidence.js data-market.js data-sessions.js data-upcoming.js data-workbench.js data.js decision-workspace.css
    desk-preferences.js experiment-analysis.js experiment-depth.js experiment-populations.js experiment-workspace.css
    experiment-workspace.js experiment.js ibm-plex-sans.woff2 manrope.ttf market-evidence.css
    mens-d1-coverage.js paper-t10-admin.js paper-t10-evidence.js paper-t10-link.js predict-icon.png pregame-evidence.js
    novig-experiment.js novig-week-report.js novig-price-audit.js novig-paper-result.js execution-settings.js operating-issues.js
    pregame-labels.js pregame-liquidity.js pregame-prices.js pregame.css price-math.js
    receipt-audit.css receipt-audit.js
    research-campaigns.js research-issues.js research-quality.js research-tools.js
    research-run.js research-workspace.css research.css
    settings-accounting.js settings.css settings.js workbench-shell.css
    workspace-format.js workspace-nav.js workspace-quote-lanes.js workspace-scope.js workspace-ui.js
""".split())
_WORKSPACE_ASSET_PATHS = {name: ASSETS / name for name in WORKSPACE_ASSETS}


def create_app(provider, owner=None, *, prepared=None, retained_output=None):
    app = web.Application(
        middlewares=[dashboard_guard(provider, logger=__name__),
                     workspace_routes.compatibility_middleware()],
        client_max_size=IMPORT_BODY_LIMIT,
        handler_args={'auto_decompress': False},
    )
    workspace_routes.mount(app, ROOT)
    sessions = owner if owner is not None else workspace_sessions.RetainedSessions(retained_output)
    workspace_sessions.mount(app, sessions)
    current_pregame_api.mount(app, health_only=True)
    activity_mode_api.mount(app, read_only=True)
    admin_database.mount(app)
    paper_t10_api.mount(app)
    receipt_audit_api.mount(app)
    if prepared is None and getattr(provider, 'remote_runtime', False):
        prepared = PreparedViews()
    research_api.mount(app, prepared=prepared)
    novig_verify.mount(app)
    snapshot_api.mount(app, retained_only=True)
    replay_api.mount(app)
    raw_price_api.mount(app)
    mount_collection(app, provider)
    async def asset(request):
        path = _WORKSPACE_ASSET_PATHS.get(request.match_info['name'])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def close(_app):
        await owner.close()

    app.router.add_get('/view/current/{name}', asset)
    if owner is not None:
        app.on_cleanup.append(close)
    return app
