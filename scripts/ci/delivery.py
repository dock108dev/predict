"""Choose delivery independently of qualification and publish only verified facts."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from pr_sql import release_plan, supplemental_sql

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from deploy import release_state as host


def observation(data, now):
    message = json.loads(data)
    host.require(
        set(message) == {"state", "observed"}
        and type(message["observed"]) is int
        and -10 <= now - message["observed"] <= 90,
        "Stale host observation",
    )
    host.validate(message["state"])
    return message


class ObservationError(ValueError):
    """Only fixed descriptions may cross the SSH boundary."""


def read_host():
    with tempfile.TemporaryDirectory() as directory:
        try:
            command = host.ssh(Path(directory))
        except (KeyError, ValueError):
            raise ObservationError(
                "Restricted SSH configuration missing or invalid. Administrator must verify the deployment environment"
            ) from None
        reply = subprocess.run(
            command,
            input="predict-observe-v1\n",
            text=True,
            capture_output=True,
            timeout=600,
            env={"PATH": os.environ["PATH"]},
        )
    if reply.returncode:
        lines = reply.stderr.splitlines()
        if reply.returncode == 255:
            reason = "Restricted SSH failed. Administrator must verify connectivity, host key and deployment key"
        elif (
            "Release requires the checked SHA and exact role digests (protocol v2)."
            in lines
        ):
            reason = "Legacy release handler rejected inventory. Administrator must verify both guard hashes and supervised adoption"
        elif "Staging evaluation in progress. Main handoff refused." in lines:
            reason = "Staging owns delivery. Wait for the staging operator to release it before replanning current main"
        elif "Missing inventory guard." in lines:
            reason = "Missing inventory guard. Administrator must verify and install the checked guard under supervised bootstrap"
        elif "Missing installation receipt." in lines:
            reason = "Missing installation receipt. Administrator must reconcile the installed revision and verify adoption under lock"
        elif (
            "Installation unverified. Reconcile services, configuration and ledger under deploy.lock."
            in lines
        ):
            reason = "Inventory refused. Administrator must reconcile the adoption receipt, services, configuration and ledger under the host lock"
        else:
            reason = "Host read failed. Administrator must check the restricted handler, inventory script, host lock and adoption receipt"
        raise ObservationError(reason)
    try:
        return observation(reply.stdout, time.time())
    except (KeyError, TypeError, ValueError) as error:
        if str(error) == "Stale host observation":
            raise ObservationError(
                "Stale host observation. Check host time and request fresh evidence"
            ) from None
        raise ObservationError(
            "Invalid inventory reply. Verify the host protocol and adoption receipt"
        ) from None


def candidate():
    rows = []
    for path in sorted((ROOT / "app/storage/migrations").glob("*.sql")):
        host.require(path.is_file() and not path.is_symlink(), "Invalid migration file")
        rows.append((path.name, host.digest(path.read_bytes())))
    (database,) = re.findall(host.PIN, (ROOT / "deploy/compose.yml").read_text())
    values = subprocess.check_output(
        [sys.executable, "deploy/image-inputs.py"], text=True
    )
    return rows, database, dict(line.split() for line in values.splitlines())


def plan(installed, rows, database, inputs, mode, grant):
    count = installed["count"]
    host.require(
        len(rows) >= count and host.ledger(rows[:count]) == installed["schema"],
        "Rewritten or incomplete migration history",
    )
    target = host.ledger(rows)
    pending = [name for name, _ in rows[count:]]
    changes = [role for role in host.ROLES if inputs[role] != installed["inputs"][role]]
    transition = database != installed["database"]
    action, reason = "deploy", "Verify the checked role digests on the host"
    if not changes and not pending and not transition:
        action, reason = (
            "unchanged",
            "Recheck the same installation after qualification",
        )
    elif mode == "maintenance":
        action, reason = (
            "maintenance",
            "Owner-dispatched maintenance. Verify the backup and ledger",
        )
    elif transition:
        action, reason = (
            "held",
            "Database pin change requires separately approved maintenance",
        )
    elif pending:
        if grant == host.batch(installed["schema"], target):
            action, reason = (
                "upgrade",
                "Check the independent host permit, drain and verify backup",
            )
        else:
            action, reason = (
                "held",
                "Owner must review the exact migration batch and window, then dispatch deploy on main",
            )
    return dict(
        action=action,
        reason=reason,
        changed=changes,
        pending=pending,
        target=target,
        expected=host.identity(installed),
        inputs=inputs,
        database=database,
    )


def qualify(base, proof):
    """A PR may have tested a smaller SQL delta than the outstanding installation."""
    if not proof or base == proof["base"]:
        return proof
    required = supplemental_sql(release_plan(base)["commands"])
    covered = supplemental_sql(release_plan(proof["base"])["commands"])
    return proof if set(required) <= set(covered) else None


def current(sha):
    tip = subprocess.check_output(
        [
            "gh",
            "api",
            "repos/dock108dev/predict/git/ref/heads/main",
            "--jq",
            ".object.sha",
        ],
        text=True,
        timeout=20,
    ).strip()
    host.require(re.fullmatch(host.REVISION, tip), "Invalid main revision")
    return tip == sha


def prepare(sha):
    mode = os.environ["MODE"]
    host.require(
        mode in ("deploy", "maintenance", "validate-only", "publish-only"),
        "Invalid intent",
    )
    proof = json.loads(os.environ.get("PROOF") or "null")
    base = "broad"
    report = dict(desired=sha, mode=mode)
    if mode in ("deploy", "maintenance") and os.environ.get("ENABLED") == "true":
        observed = observation(os.environ["OBSERVATION"], time.time())
        state = observed["state"]
        host.require(
            state["guard"] == host.digest(Path(host.__file__).read_bytes()),
            "Verify the installed inventory guard",
        )
        base = state["revision"]
        subprocess.run(["git", "merge-base", "--is-ancestor", base, sha], check=True)
        report.update(
            observed, **plan(state, *candidate(), mode, os.getenv("MIGRATION_BATCH"))
        )
        proof = qualify(base, proof)
    elif mode == "validate-only":
        report.update(action="validation", reason="No registry or host access")
    elif mode == "publish-only":
        report.update(action="publication", reason="Publish only. No host access")
    else:
        report.update(
            action="disabled", reason="Deployment disabled. Owner activation required"
        )
    report["qualification"] = (
        dict(pr=proof["number"], run=proof["run"], attempt=proof["attempt"])
        if proof
        else "combined"
    )
    if not current(sha):
        report.update(action="superseded", reason="Follow the latest main run")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        print("action=" + report["action"], file=stream)
        print("base=" + base, file=stream)
        print(
            "proof=" + (json.dumps(proof, separators=(",", ":")) if proof else ""),
            file=stream,
        )
        print("plan=" + json.dumps(report, separators=(",", ":")), file=stream)
    return report


def confirm(report, manifest, sha):
    host.require(report["desired"] == sha, "Wrong delivery plan")
    state = read_host()
    actual = state["state"]
    host.require(
        report["action"] in ("deploy", "upgrade", "maintenance", "unchanged"),
        "Invalid handoff action",
    )
    if report["action"] == "unchanged":
        host.require(
            host.identity(actual) == report["expected"],
            "Installation changed during qualification",
        )
        outcome = "unchanged" if current(sha) else "superseded"
    elif actual["revision"] != sha:
        if not current(sha):
            outcome = "superseded"
        else:
            return (
                report
                | state
                | dict(
                    action="held",
                    reason="Target absent. Inspect host refusal and replan on current main",
                )
            )
    else:
        host.require(
            manifest["sha"] == sha
            and actual["guard"] == report["state"]["guard"]
            and actual["images"] == {i["role"]: i["digest"] for i in manifest["images"]}
            and actual["inputs"] == report["inputs"]
            and actual["schema"] == report["target"]
            and actual["database"] == report["database"]
            and actual["cluster"] == report["state"]["cluster"]
            and actual["services"] == report["state"]["services"],
            "Unverified installation",
        )
        outcome = "installed" if os.environ["HANDOFF"] == "success" else "recovered"
    return (
        report
        | state
        | dict(
            action=outcome,
            reason="Follow the newest main run"
            if outcome == "superseded"
            else "Verified against running services. No repeat handoff",
        )
    )


def publish(report, stage):
    report = dict(
        report,
        stage=stage,
        run=os.getenv("GITHUB_RUN_ID"),
        attempt=os.getenv("GITHUB_RUN_ATTEMPT"),
    )
    folder = Path("test-results") / stage
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "delivery.json").write_text(json.dumps(report, indent=2))
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as out:
        print(
            f"## Delivery {stage} · {report['action']}\n\nDesired `{report['desired']}`. {report['reason']}.\n",
            file=out,
        )
        if report["action"] == "uncertain":
            print(
                "Installed revision, roles and schema unknown. Reconcile before retry.\n",
                file=out,
            )
        if qualification := report.get("qualification"):
            proof = (
                "Full on main"
                if qualification == "combined"
                else f"PR #{qualification['pr']} run {qualification['run']} attempt {qualification['attempt']}"
            )
            print(f"Qualification · {proof}\n", file=out)
        if state := report.get("state"):
            print(
                f"Observed at Unix time {report['observed']} · installed `{state['revision']}` · "
                f"{state['count']} migrations · ledger `{state['schema']}` · config `{state['configuration']}`\n",
                file=out,
            )
            print(f"PostgreSQL `{state['database']}`\n", file=out)
            for role, image in state["images"].items():
                print(
                    f"- {role} ({'verified' if role in state['services'] else 'disabled'}) `{image}`",
                    file=out,
                )
            print(
                "\nChanged role inputs · " + (", ".join(report["changed"]) or "none"),
                file=out,
            )
            print(
                "\nPlanned migrations · " + (", ".join(report["pending"]) or "none"),
                file=out,
            )


def main(stage):
    sha = os.environ["GITHUB_SHA"]
    started = time.monotonic()
    try:
        host.require(
            os.environ["GITHUB_REF"] == "refs/heads/main"
            and subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                text=True,
                env={"PATH": os.environ["PATH"]},
            ).strip()
            == sha,
            "Wrong checkout",
        )
        if stage == "observe":
            result = read_host()
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
                print(
                    "observation=" + json.dumps(result, separators=(",", ":")),
                    file=stream,
                )
            return
        if stage == "plan":
            result = prepare(sha)
        else:
            result = confirm(
                json.loads(os.environ["DELIVERY_PLAN"]),
                json.loads(os.environ.get("RELEASE_MANIFEST") or "null"),
                sha,
            )
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        subprocess.SubprocessError,
    ) as error:
        if isinstance(error, ObservationError) or (
            type(error) is ValueError
            and str(error)
            in {
                "Rewritten or incomplete migration history",
                "Verify the installed inventory guard",
                "Installation changed during qualification",
                "Stale host observation",
            }
        ):
            reason = str(error)
        elif stage == "observe" and isinstance(error, subprocess.TimeoutExpired):
            reason = "Observation timed out. Check connectivity and active host work before requesting a fresh inventory"
        else:
            reason = "Reconcile the installed roles, controls and ledger before retry"
        publish(dict(desired=sha, action="uncertain", reason=reason, state=None), stage)
        raise SystemExit(
            f"Installation unknown. {reason}. No automatic retry."
        ) from None
    publish(result | dict(seconds=round(time.monotonic() - started, 2)), stage)
    if stage == "handoff" and result["action"] == "held":
        raise SystemExit(
            "Installation outstanding. Review the handoff and current main."
        )


if __name__ == "__main__":
    main(*sys.argv[1:])
