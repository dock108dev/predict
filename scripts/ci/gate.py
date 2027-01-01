"""Same-workflow required gate; unexpected skips, missing jobs and failures fail."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess

from pr_sql import pr_plan, preview, release_plan
from pr_validation import pr_identity
from reporting import behavior_table, run_reference, safe, step_status
from required_evidence import evaluate as evaluate_evidence

REQUIRED = ("offline", "quality", "postgres", "browser")
CHECKS = {
    "offline": (
        "Offline product and client suites",
        "Catches price, comparison and contract regressions",
        "Offline checks and its JUnit, coverage and client logs",
    ),
    "quality": (
        "Source validation, security and fresh package install",
        "Catches workflow errors, unsafe dependencies and missing distribution assets",
        "Source, security and package summary and artifact",
    ),
    "postgres": (
        "PostgreSQL migrations, admission and publication suites",
        "Protects durable data, current prices and rollback behavior",
        "SQL migrations and boards summaries for every shard",
    ),
    "browser": (
        "Ordinary browser and keyboard journeys",
        "Checks core tasks at desktop and mobile sizes",
        "Ordinary browser journey and its synthetic JUnit results",
    ),
}


def evaluate(needs, *, supplemental=False):
    if not isinstance(needs, dict) or set(needs) != {
        *REQUIRED,
        "measurement",
        "supplemental",
    }:
        return False, ["Required job set is missing or unexpected"]
    errors = []
    for name in REQUIRED:
        status = step_status(needs, name, "result")
        if status != "PASS":
            errors.append(f"{name} · {status}")
    sql = step_status(needs, "supplemental", "result")
    if sql != ("PASS" if supplemental else "SKIPPED"):
        errors.append(f"Supplemental PR SQL plan or execution mismatch · {sql}")
    quality = needs["quality"]
    outputs = quality.get("outputs") if isinstance(quality, dict) else None
    measure = outputs.get("measure") if isinstance(outputs, dict) else None
    result = step_status(needs, "measurement", "result")
    if measure not in ("true", "false") or result != (
        "PASS" if measure == "true" else "SKIPPED"
    ):
        errors.append(f"Coverage request or execution mismatch · {result}")
    return not errors, errors


def main():
    event = os.environ.get("GITHUB_EVENT_NAME")
    base = os.environ.get("RELEASE_BASE")
    identity = selection = None
    comparison_error = None
    try:
        if base and event == "pull_request":
            raise ValueError("PR validation requires the test merge")
        if base:
            selected = release_plan(base)
            selection = preview(base, selected)
        elif event == "pull_request":
            identity = pr_identity()
            selection = pr_plan(identity)
        elif (
            os.getenv("CI_COMBINED") == "true"
            and os.getenv("GITHUB_REF") == "refs/heads/main"
        ):
            comparison_error = "Missing installed release comparison"
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        comparison_error = "Cannot establish the tested comparison and supplemental SQL"
    supplemental = bool(selection and selection["supplemental_sql"])
    try:
        needs = json.loads(os.environ.get("NEEDS_JSON", "{}"))
        passed, errors = evaluate(needs, supplemental=supplemental)
    except ValueError:
        needs = None
        passed, errors = False, ["Required job results are malformed JSON"]
    evidence_errors, evidence = evaluate_evidence(
        Path("test-results/signals-inputs/current"),
        os.environ.get("GITHUB_SHA"),
        os.environ.get("GITHUB_RUN_ID"),
        os.environ.get("GITHUB_RUN_ATTEMPT"),
        os.environ.get("GITHUB_REPOSITORY", ""),
        event=event,
        pr_selection=selection,
    )
    if comparison_error:
        evidence_errors.append(comparison_error)
    errors.extend(evidence_errors)
    passed = passed and not evidence_errors
    if passed and base:
        from staging_checks import obligations, verify_full_ownership

        try:
            required, _ = obligations(selected, base, os.environ["GITHUB_SHA"])
            verify_full_ownership(
                Path("test-results/signals-inputs/current"), evidence, required
            )
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
            errors.append("Release selection is outside the verified Full collection")
            passed = False
    staging = None
    if (
        passed
        and event == "push"
        and os.environ.get("GITHUB_REF") == "refs/heads/staging"
    ):
        from staging_checks import verified_selection

        try:
            staging = verified_selection(
                Path("test-results/signals-inputs/current"),
                evidence,
                os.environ["GITHUB_SHA"],
                os.environ["GITHUB_RUN_ATTEMPT"],
            )
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
            errors.append(f"Staging selection: {error}")
            passed = False
    output = Path("test-results/readiness")
    output.mkdir(parents=True, exist_ok=True)
    statuses = {name: step_status(needs, name, "result") for name in REQUIRED}
    sql_status = step_status(needs, "supplemental", "result")
    if supplemental and sql_status != "PASS":
        statuses["postgres"] = "FAIL"
    evidence_statuses = {
        name: "PASS"
        if len(rows := [row for row in evidence.values() if row["lane"] == name])
        == (4 + int(supplemental) if name == "postgres" else 1)
        and all(row["status"] == "PASS" for row in rows)
        else "FAIL"
        for name in REQUIRED
    }
    full_diagnostics = (
        os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and os.environ.get("FULL_DIAGNOSTICS") == "true"
    )
    value = dict(
        schema=1,
        overall="PASS" if passed else "FAIL",
        timestamp=datetime.now(timezone.utc).isoformat(),
        tested_sha=os.environ.get("GITHUB_SHA"),
        run_id=os.environ.get("GITHUB_RUN_ID"),
        pr=identity,
        pr_head_sha=os.environ.get("PR_HEAD_SHA"),
        event=os.environ.get("GITHUB_EVENT_NAME"),
        ref=os.environ.get("GITHUB_REF"),
        run_url=os.environ.get("CI_RUN_URL"),
        run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT"),
        checks={
            name: needs.get(name, {}).get("result", "NOT RUN")
            if isinstance(needs, dict) and isinstance(needs.get(name, {}), dict)
            else "NOT RUN"
            for name in REQUIRED
        },
        release_base=base,
        supplemental_sql=sql_status,
        measurement=step_status(needs, "measurement", "result"),
        check_status=statuses,
        evidence_status=evidence_statuses,
        errors=errors,
        evidence=evidence,
        baseline=None,
        execution_policy="Full validation checks registered lanes against the same run's default collection",
        full_diagnostics=full_diagnostics,
    )
    if staging is not None:
        value["staging"] = staging
    (output / "metrics.json").write_text(json.dumps(value, indent=2) + "\n")
    text = "## CI readiness — " + value["overall"] + "\n\n"
    text += behavior_table(
        [
            (
                CHECKS[name][0],
                "FAIL"
                if statuses[name] == "PASS" and evidence_statuses[name] != "PASS"
                else statuses[name],
                *CHECKS[name][1:],
            )
            for name in REQUIRED
        ],
        "Full validation requires matching candidate and run reports, every registered JUnit case from quality/collected.txt and the exact targets for all four SQL shards. Partial reruns reuse older artifacts only for retained successful jobs verified through Actions. Browser and database tests use synthetic inputs. Provider coverage, installed performance and release acceptance require separate evidence.",
    )
    text += (
        f"Tested SHA `{safe(value['tested_sha'])}`. PR head `{safe(value['pr_head_sha'])}`. "
        f"Event {safe(value['event'])}, "
        f"ref `{safe(value['ref'])}`, attempt {safe(value['run_attempt'])}. {run_reference()}.\n"
    )
    text += f"\nSupplemental PR SQL · {sql_status} (required when the comparison selects extra targets).\n"
    text += f"\nCombined application coverage · {value['measurement']} (required when requested).\n"
    text += "\n### Why these tests ran\n\n"
    text += (
        "Manual full diagnostics requested: behavior lanes may run despite a failed quality job. "
        if full_diagnostics
        else "Behavior lanes wait for the source, security and package job to succeed. "
    )
    text += (
        "Full validation runs every registered behavior lane. Its result cannot authorize "
        "a deployment. Required failure, cancellation, "
        "missing work or a skipped lane keeps readiness failed. "
        "A quality failure can intentionally prevent behavior execution; that skip "
        "is not a behavior pass. The manual override never bypasses readiness.\n"
    )
    if evidence:
        text += "\n### Required evidence\n\n"
        text += (
            "\n".join(
                f"- `{safe(row['artifact'])}`: {row['status']}; "
                + (
                    "retained successful job"
                    if str(row["attempt"]) != str(value["run_attempt"])
                    else "current attempt"
                )
                for row in evidence.values()
            )
            + "\n"
        )
    if errors:
        text += (
            "\nRequired jobs to inspect in this run\n\n"
            + "\n".join("- " + safe(error) for error in errors)
            + "\n"
        )
    (output / "summary.md").write_text(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text(text)
    print("CI readiness: " + ("PASS" if passed else "FAIL"))
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
