"""Build and install fresh output, then check imports/assets outside the checkout."""

import argparse
from hashlib import sha256
import json
import os
import platform
import shutil
from pathlib import Path
from fnmatch import fnmatch
import tomllib
import subprocess
import sys
import tempfile
import time
import zipfile


UI_ASSETS = frozenset(
    {
        "app/dashboard/opportunity_static/current/manrope.ttf",
        "app/dashboard/opportunity_static/current/manrope-OFL.txt",
        "app/dashboard/opportunity_static/current/barlow-semi-condensed-600.ttf",
        "app/dashboard/opportunity_static/current/barlow-OFL.txt",
        "app/dashboard/opportunity_static/current/ibm-plex-sans.woff2",
        "app/dashboard/opportunity_static/current/ibm-plex-sans-OFL.txt",
        "app/dashboard/opportunity_static/current/predict-icon.png",
        "app/dashboard/opportunity_static/current/sora-400.ttf",
        "app/dashboard/opportunity_static/current/sora-500.ttf",
        "app/dashboard/opportunity_static/current/sora-600.ttf",
        "app/dashboard/opportunity_static/current/sora-700.ttf",
        "app/dashboard/opportunity_static/current/sora-LICENSE.txt",
    }
)


def validate_wheel(names, source):
    manifest = source / "pyproject.toml"
    package = tomllib.loads(manifest.read_text()) if manifest.is_file() else {}
    setuptools = package.get("tool", {}).get("setuptools", {})
    offline_assets = setuptools.get("exclude-package-data", {}).get("app.dashboard", ())
    expected = {
        p.relative_to(source).as_posix()
        for p in (source / "app").rglob("*")
        if p.is_file()
        and "__pycache__" not in p.parts
        and not any(
            fnmatch(p.relative_to(source).as_posix(), "app/dashboard/" + asset)
            for asset in offline_assets
        )
        and (
            p.suffix in {".py", ".json", ".js", ".css", ".html", ".sql"}
            or p.relative_to(source).as_posix() in UI_ASSETS
            or p.suffix in {".pdf", ".txt", ".md", ".gz"}
            and source / "app/fixtures" in p.parents
        )
    }
    actual = {n for n in names if n.startswith("app/")}
    if expected - actual:
        raise ValueError(
            "Missing package inputs: " + ", ".join(sorted(expected - actual))
        )
    if actual - expected:
        raise ValueError(
            "Unexpected/stale package inputs: " + ", ".join(sorted(actual - expected))
        )
    if any(
        n.startswith(("offline/", "tests/", "evidence/", ".env", ".local/"))
        for n in names
    ):
        raise ValueError("Private/check-out-only inputs entered wheel")


def copy_source(root, source):
    """Match a publishable checkout; ignored local catalogs cannot qualify a build."""
    names = (
        subprocess.check_output(
            [
                "git",
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                "--",
                "app",
                "pyproject.toml",
                "README.md",
            ],
            cwd=root,
            timeout=15,
        )
        .decode()
        .split("\0")
    )
    for name in set(names) - {""}:
        path = root / name
        if path.is_symlink():
            raise ValueError("Package input must be an ordinary file: " + name)
        if not path.is_file():
            continue  # A tracked deletion is absent from the candidate.
        destination = source / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)


def smoke_environment(root):
    """Force runtime checks to use no PostgreSQL server."""
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("PG")
    }
    socket = str(root / "pgsocket-absent")
    environment.update(PGHOST=socket, PREDICT_DB_SOCKET=socket)
    return environment


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report-dir", default="test-results/package")
    report = Path(parser.parse_args().report_dir)
    if report.exists() and any(report.iterdir()):
        parser.error(
            "Use an empty package report directory; existing evidence is preserved"
        )
    report.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="predict-package-") as folder:
        root = Path(folder)
        source = root / "source"
        source.mkdir()
        copy_source(Path.cwd(), source)
        subprocess.run(
            [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(root)],
            check=True,
            timeout=120,
            cwd=source,
        )
        (wheel,) = root.glob("*.whl")
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            validate_wheel(names, source)
        subprocess.run(
            [sys.executable, "-m", "venv", str(root / "env")],
            check=True,
            timeout=60,
        )
        python = root / "env/bin/python"
        subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--require-hashes",
                "-r",
                str(Path("requirements-ci.txt").resolve()),
            ],
            check=True,
            timeout=180,
        )
        subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--force-reinstall",
                str(wheel),
            ],
            check=True,
            timeout=60,
        )
        code = """
from pathlib import Path
import app.dashboard.current_contract, app.collection.current_service
import app.dashboard.workspace_app, app.normalization, app.storage
import importlib.util
import sys
import app.dashboard
root = Path(app.dashboard.__file__).parent
for name in ('index.html', 'current.js', 'arbs.html', 'arbs.js', 'admin.html', 'admin.js',
             'research.html', 'research.js', 'research.css',
             'ev.html', 'ev.js', 'coverage.html', 'coverage.js', 'comparison-board.js',
             'comparison-view.js', 'stored.html', 'stored.js',
             'stored.css', 'ui-common.js', 'coverage-shell.js',
             'sora-400.ttf', 'sora-500.ttf', 'sora-600.ttf', 'sora-700.ttf', 'sora-LICENSE.txt',
             'manrope.ttf', 'manrope-OFL.txt', 'barlow-semi-condensed-600.ttf',
             'ibm-plex-sans.woff2', 'ibm-plex-sans-OFL.txt', 'workbench-shell.css',
             'barlow-OFL.txt', 'desk.html', 'desk.js', 'desk.css', 'desk-components.css', 'desk-preferences.js',
             'desk-ticketboard.css', 'desk-ticketboard.js',
             'desk-bootstrap.js', 'desk-drawer.js', 'desk-inspection.js', 'desk-stability.js',
             'desk-polling.js', 'desk-quote-display.js', 'opportunity-cards.js', 'predict-icon.png'):
    assert (root / 'opportunity_static/current' / name).is_file(), name
assert '/env/' in str(root), root
retired_assets = ('pregame-explanation.js', 'pregame-ranking.js', 'research-ledger.js',
                  'research-results.js', 'scanner.js', 'scanner.css', 'scanner.html')
assert not any((root / 'opportunity_static/current' / name).exists() for name in retired_assets)
for name in ('offline', 'app.collection.scanner_worker', 'app.dashboard.scanner_api',
             'app.collection.current_aggregate', 'app.collection.current_account_recovery',
             'app.reference.odds_sample', 'app.research.paper_first_decisions',
             'app.research.paper_results', 'app.storage.paper_result_queue',
             'app.dashboard.paper_api'):
    assert importlib.util.find_spec(name) is None, name

# Imports alone do not prove that current model evidence survived packaging.
from app.comparison.conditional_benchmark import basis
from app.comparison.current_dependencies import instant
for venue in ('novig', 'polymarket_us'):
    assert basis(venue)['sha256']
    assert basis(venue, at=instant('2026-10-29T01:00:00Z'))['sha256']
    assert basis(venue, at=instant('2026-10-31T01:00:00Z'))['sha256']
from app.storage.current_games import engine_binding
assert engine_binding()
from app.comparison.native_scoring_scope import source_rules
rules=source_rules()
for native_type in ('KXNBAGAME', 'KXNHLGAME', 'KXNHLSPREAD', 'KXNHLTOTAL'):
    assert any(r['native_type']==native_type and r['evidence_available'] for r in rules), native_type
from unittest.mock import patch
from app.research import apply_nov23_audit
with (
    patch.object(apply_nov23_audit, 'connect', side_effect=AssertionError('Unexpected database access')),
    patch.object(apply_nov23_audit, 'apply_audit', side_effect=AssertionError('Unexpected audit application')),
):
    plan = apply_nov23_audit.audit()
    assert plan['date'] == '2026-11-23' and len(plan['run_report_revision']) == 64 and plan['issues']
import asyncio, aiohttp, re
from aiohttp import web
from types import SimpleNamespace
async def smoke():
    async def close(): pass
    owner=SimpleNamespace(close=close, session=None)
    from app.dashboard.current_state import CurrentStateProvider
    provider=CurrentStateProvider()
    provider.database_mode = True
    app=app_module.create_app(provider, owner)
    assert 'app.dashboard.coverage_owner' not in sys.modules
    assert 'app.dashboard.multi_game_server' not in sys.modules
    runner=web.AppRunner(app)
    await runner.setup()
    try:
        site=web.TCPSite(runner,'127.0.0.1',0)
        await site.start()
        url='http://127.0.0.1:'+str(site._server.sockets[0].getsockname()[1])
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as client:
            # Fetch the wheel through the installed allowlist. A packaged
            # file can still return 404 when requested by its importing page.
            checked = set()
            for path, script in (
                ('/', 'dashboard.js'),
                ('/data', 'data-workbench.js'),
                ('/paper-trading', 'paper-trading.js'),
                ('/admin?section=support', 'support.js'),
                ('/settings', 'settings.js'),
            ):
                async with client.get(url+path) as response:
                    assert response.status==200,(path,response.status)
                    html = await response.text()
                    assert 'data-workspace-nav' in html and ('/view/current/'+script) in html, path
                pending = [script, 'workspace-nav.js']
                while pending:
                    name = pending.pop()
                    if name in checked:
                        continue
                    checked.add(name)
                    async with client.get(url+'/view/current/'+name) as response:
                        assert response.status==200,(name,response.status)
                        assert 'javascript' in response.content_type, name
                        source = await response.text()
                    pending.extend(re.findall(r'''(?:from\\s+|import\\s*)['"]\\./([\\w.-]+\\.js)['"]''', source))
            for path, destination in (
                ('/research', '/paper-trading'),
                ('/experiments', '/paper-trading'),
                ('/research?section=experiments&campaign=exact', '/admin?section=support&campaign=exact'),
                ('/opportunities', '/'),
                ('/browse-odds', '/data'),
                ('/game?game_key=smoke', '/data?game_key=smoke'),
                ('/replay?dataset=frozen', '/data?dataset=frozen'),
            ):
                async with client.get(url+path, allow_redirects=False) as response:
                    assert response.status==302 and response.headers['Location']==destination, (path,response.status)
            for path in ('/arbs', '/scanner', '/my-bets', '/trading-fees', '/api/current'):
                async with client.get(url+path) as response:
                    assert response.status==410,(path,response.status)
            for name in retired_assets:
                async with client.get(url+'/view/current/'+name) as response:
                    status = 410 if name.endswith('.html') else 404
                    assert response.status==status,(name,response.status)
            for path in ('/api/bet-journal', '/api/scanner/summaries', '/api/comparison-current'):
                async with client.get(url+path) as response:
                    assert response.status==404,(path,response.status)
            for path in ('/replay?dataset=practice', '/data?dataset=synthetic',
                         '/api/odds-replay?dataset=practice', '/api/odds-replay/details?dataset=synthetic'):
                async with client.get(url+path) as response:
                    assert response.status==422,(path,response.status)
            from app.dashboard.saved_preview import fixed
            assert fixed('0.40')=='0.4'
    finally:
        await runner.cleanup()
from app.dashboard import workspace_app as app_module
asyncio.run(smoke())
"""
        environment = smoke_environment(root)
        subprocess.run(
            [str(python), "-I", "-c", code],
            cwd=root,
            env=environment,
            check=True,
            timeout=30,
        )
        subprocess.run(
            [str(python), "-I", "-m", "app.dashboard", "--help"],
            cwd=root,
            env=environment,
            check=True,
            timeout=30,
        )
        inventory = subprocess.check_output(
            [
                str(python),
                "-I",
                "-c",
                "import importlib.metadata as m,json; print(json.dumps(sorted([dict(name=d.metadata['Name'],version=d.version,license_expression=d.metadata.get('License-Expression')) for d in m.distributions()],key=lambda d:d['name'].lower())))",
            ],
            cwd=root,
            env=environment,
            text=True,
            timeout=30,
        )
        result = {
            "status": "PASS",
            "wheel_bytes": wheel.stat().st_size,
            "wheel_sha256": sha256(wheel.read_bytes()).hexdigest(),
            "files": len(names),
            "seconds": round(time.monotonic() - started, 3),
            "baseline": None,
            "tested_sha": os.environ.get("GITHUB_SHA"),
            "run_id": os.environ.get("GITHUB_RUN_ID"),
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "installed_dependencies": json.loads(inventory),
            "smoke": "installed HTTP routes and empty current provider; no acquisition",
            "asset_contract": "all declared application source/data/assets; no stale wheel inputs",
        }
        (report / "metrics.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
