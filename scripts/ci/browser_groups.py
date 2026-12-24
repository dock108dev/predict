"""Run isolated Chromium groups on one runner, retaining the existing evidence."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys
from xml.etree import ElementTree as ET

from lane_targets import SQL_BROWSER
from reporting import junit

ORDINARY_GROUPS = ("group-1", "group-2")

# Approximate call times from Full validation 51673933333. The SQL group
# took 206 seconds and ordinary modules took 418 seconds in series.
SECONDS = {
    "test_activity_mode_ui": 17,
    "test_admin_workspace": 17,
    "test_bet_journal": 26,
    "test_boards": 9,
    "test_dashboard_workspace": 79,
    "test_desk_navigation": 10,
    "test_experiment_workspace": 5,
    "test_first_run": 9,
    "test_live_comparison": 14,
    "test_paper_campaigns": 14,
    "test_personal_data_workspace": 10,
    "test_predict_usability": 5,
    "test_pregame_current": 27,
    "test_pregame_games_arbs": 15,
    "test_pregame_price_formats": 10,
    "test_pregame_sprint": 15,
    "test_prism": 11,
    "test_ranked_desk_journey": 8,
    "test_research_workspace": 6,
    "test_resume": 11,
    "test_sc04": 60,
    "test_sc05": 24,
}


def groups(paths):
    parts = [[] for _ in ORDINARY_GROUPS]
    totals = [0] * len(parts)

    def cost(path):
        return SECONDS.get(Path(path).stem, 4)

    for name in sorted(paths, key=lambda p: (-cost(p), p)):
        index = totals.index(min(totals))
        parts[index].append(name)
        totals[index] += cost(name)
    if not all(parts):
        raise ValueError("Missing ordinary browser group")
    return [sorted(part) for part in parts]


def combine(root):
    result = ET.Element("testsuites")
    seen = set()
    for group in ORDINARY_GROUPS:
        path = root / group / "junit.xml"
        cases, _, _ = junit(path)
        for case in cases:
            key = case.attrib["classname"], case.attrib["name"]
            if key in seen:
                raise ValueError("Duplicate browser case across groups")
            seen.add(key)
        tree = ET.parse(path).getroot()
        result.extend([tree] if tree.tag == "testsuite" else tree.findall("testsuite"))
    # The readiness reporter reads this optional sample at the job root.
    samples = list(root.glob("group-*/desk-paint.json"))
    if len(samples) > 1:
        raise ValueError("Ambiguous browser paint sample")
    if samples:
        shutil.copyfile(samples[0], root / "desk-paint.json")
    ET.ElementTree(result).write(root / "junit.xml", encoding="utf-8")


def main():
    root = Path(os.environ["PREDICT_CI_REPORT_ROOT"])
    paths = {
        path.as_posix()
        for pattern in ("test_*.py", "*_test.py")
        for path in Path("browser_tests").rglob(pattern)
    }
    if not SQL_BROWSER <= paths:
        raise ValueError("Missing SQL browser inputs")
    parts = groups(paths - SQL_BROWSER)
    root.mkdir(parents=True, exist_ok=True)

    def run(group, inputs):
        workspace = root / group
        env = dict(os.environ, PREDICT_CI_REPORT_ROOT=str(workspace.resolve()))
        if group in ORDINARY_GROUPS:
            workspace.mkdir()
            command = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                *inputs,
                "--junitxml",
                str(workspace / "junit.xml"),
            ]
        else:
            command = [
                sys.executable,
                "scripts/ci/postgres.py",
                "--report-dir",
                str(workspace),
                "--tests",
                *inputs,
            ]
        print("Browser group", group, inputs, flush=True)
        return subprocess.run(command, env=env).returncode

    # Keep all failures and diagnostics. A rerun replaces the entire browser
    # job, so reports never cross GitHub run attempts within a group.
    workspaces = ["workspace-sql", *ORDINARY_GROUPS]
    with ThreadPoolExecutor(max_workers=len(workspaces)) as pool:
        codes = list(pool.map(run, workspaces, [sorted(SQL_BROWSER), *parts]))
    combine(root)
    if any(codes):
        raise SystemExit(f"Browser group exit codes {codes}")


if __name__ == "__main__":
    main()
