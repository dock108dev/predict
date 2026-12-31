"""Compare the candidate's migration history with the last confirmed installation."""

import json
import os
from pathlib import Path
import re
import subprocess
from zipfile import BadZipFile

from fast_checks import ROOT, checkout_sha, github, installed_release

MIGRATIONS = "app/storage/migrations/"


def migration_history(entries):
    # Store._migration_status checks the sorted filenames and contents as a prefix.
    history = {}
    for entry in entries:
        path = entry["path"]
        if not path.startswith(MIGRATIONS) or not path.endswith(".sql"):
            continue
        name = path.removeprefix(MIGRATIONS)
        if (
            not re.fullmatch(r"[0-9]+_[A-Za-z0-9_]+\.sql", name)
            or name in history
            or entry["mode"] != "100644"
            or not re.fullmatch(r"[0-9a-f]{40}", entry["sha"])
        ):
            raise ValueError("Invalid migration tree")
        history[name] = entry["sha"]
    if not history:
        raise ValueError("Missing migration tree")
    return sorted(history.items())


def pending_migrations(repository, base, head):
    # The push diff misses previously held changes. GitHub's compare endpoint
    # also caps the file list at 300. Read the installed tree by immutable SHA.
    tree = json.loads(github(f"repos/{repository}/git/trees/{base}?recursive=1"))
    if tree["truncated"] is not False:
        raise ValueError("Incomplete installed migration history")
    installed = migration_history(tree["tree"])
    files = subprocess.check_output(
        ["git", "ls-tree", "-rz", head, "--", MIGRATIONS], cwd=ROOT, text=True
    )
    candidate = migration_history(
        dict(mode=mode, sha=sha, path=path)
        for mode, _, sha, path in (
            row.split(maxsplit=3) for row in files.split("\0") if row
        )
    )
    if candidate[: len(installed)] != installed:
        raise ValueError("Candidate rewrites installed migration history")
    return [name for name, _ in candidate[len(installed) :]]


def main():
    head = checkout_sha()
    if head != os.environ["GITHUB_SHA"] or not re.fullmatch("[0-9a-f]{40}", head):
        raise ValueError("Migration check requires the exact candidate checkout")
    repository = os.environ["GITHUB_REPOSITORY"]
    summary = Path(os.environ["GITHUB_STEP_SUMMARY"])
    try:
        base, run = installed_release(
            repository, os.environ["GITHUB_RUN_ID"], for_schema=True
        )
        pending = pending_migrations(repository, base, head)
    except (
        KeyError,
        TypeError,
        ValueError,
        BadZipFile,
        OSError,
        subprocess.SubprocessError,
    ):
        with summary.open("a") as stream:
            print(
                "**Schema unverified.** No ordinary handoff. Reconcile the last deployment "
                "receipt and migration history before retrying.",
                file=stream,
            )
        raise SystemExit(
            "Cannot verify installed migration history. No handoff."
        ) from None

    with summary.open("a") as stream:
        print(
            f"Compared migrations in `{head}` with installed `{base}` (run {run}).\n",
            file=stream,
        )
        if pending:
            change = (
                f"New migration `{pending[0]}`."
                if len(pending) == 1
                else f"{len(pending)} new migrations starting with `{pending[0]}`."
            )
            print(
                f"**Maintenance required.** {change} "
                "Ordinary deployment skipped. After separate approval "
                "for backup and migration, run CI on current main with `mode=maintenance`.",
                file=stream,
            )
            print("::notice::Maintenance required. Ordinary deployment skipped.")
        else:
            print(
                "Migration history matches. The host still verifies the live schema.",
                file=stream,
            )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print("schema=" + ("pending" if pending else "current"), file=output)


if __name__ == "__main__":
    main()
