"""Capture only authored function ranges, never V8 source text or request URLs."""

import json
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "app/dashboard/opportunity_static/current"
GENERATED = {"appearance-policy.js", "pregame-ranking.js", "scanner.js", "stored.js"}


def modules():
    return {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "app/dashboard").rglob("*.js")
        if path.parent != STATIC or path.name not in GENERATED
    }


def capture(profiles, source, output):
    inventory = modules()
    entries = {}
    if not profiles:
        raise ValueError("Missing V8 profile")
    for profile in profiles:
        for script in profile["result"]:
            url = urlsplit(script["url"])
            if source.startswith("chromium-") and url.hostname == "predict.fixture":
                # The fixture serves assets by basename from this one directory.
                path = STATIC / Path(url.path).name
            elif source.startswith("node-") and url.scheme == "file":
                path = Path(unquote(url.path))
            else:
                continue
            if not path.is_relative_to(ROOT):
                continue
            name = path.relative_to(ROOT).as_posix()
            if name not in inventory:
                continue
            for function in script["functions"]:
                outer = function["ranges"][0]
                start, end = outer["startOffset"], outer["endOffset"]
                if start == 0 and not function["functionName"]:
                    continue  # Top-level script execution is not a function call.
                key = (name, start, end)
                entries[key] = entries.get(key, False) or outer["count"] > 0
    value = dict(
        source=source,
        sha=os.environ["GITHUB_SHA"],
        run=os.environ["GITHUB_RUN_ID"],
        attempt=os.environ["GITHUB_RUN_ATTEMPT"],
        functions=[[*key, hit] for key, hit in sorted(entries.items())],
    )
    (output / f"v8-{source}.json").write_text(json.dumps(value))


def start_chromium(tab):
    if not os.environ.get("PREDICT_CI_COVERAGE"):
        return None
    session = tab.context.new_cdp_session(tab)
    session.send("Profiler.enable")
    session.send(
        "Profiler.startPreciseCoverage", {"callCount": True, "detailed": False}
    )
    return session


def finish_chromium(session, width):
    if session:
        profile = session.send("Profiler.takePreciseCoverage")
        session.send("Profiler.stopPreciseCoverage")
        session.detach()
        capture(
            [profile],
            f"chromium-{width}",
            Path(os.environ["PREDICT_CI_COVERAGE"]).parent,
        )


def summarize(directory, expected):
    files = list(directory.glob("v8-*.json"))
    if {p.name for p in files} != {f"v8-{k}.json" for k in expected}:
        raise ValueError("Missing or unexpected JavaScript measurement")
    inventory = modules()
    entries = {}
    empty = []
    for path in files:
        data = json.loads(path.read_text())
        key = path.stem.removeprefix("v8-")
        if (data["source"], data["sha"], data["run"], data["attempt"]) != (
            key,
            os.environ["GITHUB_SHA"],
            os.environ["GITHUB_RUN_ID"],
            str(expected[key]),
        ):
            raise ValueError("JavaScript measurement identity mismatch")
        seen = set()
        for name, start, end, hit in data["functions"]:
            identity = (name, start, end)
            if (
                name not in inventory
                or type(start) is not int
                or type(end) is not int
                or not 0 <= start < end
                or type(hit) is not bool
                or identity in seen
            ):
                raise ValueError("Invalid or duplicate JavaScript function range")
            seen.add(identity)
            entries[identity] = entries.get(identity, False) or hit
        if not seen:
            empty.append(key)
    if not entries:
        raise ValueError("No authored JavaScript observed")
    measured = {name for name, _, _ in entries}
    return dict(
        sources=len(expected),
        unmapped_sources=sorted(empty),
        loaded_files=len(measured),
        unmeasured_files=sorted(inventory - measured),
        covered_functions=sum(entries.values()),
        observed_functions=len(entries),
        files={
            name: dict(
                covered=sum(
                    hit for (file, _, _), hit in entries.items() if file == name
                ),
                observed=sum(file == name for file, _, _ in entries),
            )
            for name in sorted(measured)
        },
    )
