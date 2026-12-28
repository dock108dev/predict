"""Identify which attempt actually executed each successful Actions job."""

from datetime import datetime
import json
import os
import subprocess
from urllib.parse import urlencode


def actions(repo, endpoint, **kwargs):
    path = f"repos/{repo}/actions/{endpoint}"
    if kwargs:
        path += "?" + urlencode(kwargs)
    result = subprocess.check_output(
        ["gh", "api", path], timeout=10, stderr=subprocess.DEVNULL
    )
    return json.loads(result)


def execution_jobs(repo, run, attempt, fetch):
    """GitHub can copy successful jobs under new IDs on a partial rerun."""

    revision = os.environ.get(
        "PR_HEAD_SHA"
        if os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
        else "GITHUB_SHA"
    )

    def inventory(endpoint, **params):
        data = fetch(repo, f"runs/{run}/{endpoint}", per_page=100, **params)
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if (
            not isinstance(jobs, list)
            or data.get("total_count") != len(jobs)
            or any(
                not isinstance(j, dict)
                or type(j.get("id")) is not int
                or j["id"] <= 0
                or str(j.get("run_id")) != str(run)
                or not revision
                or j.get("head_sha") != revision
                for j in jobs
            )
            or len({j["id"] for j in jobs}) != len(jobs)
        ):
            raise ValueError("Rerun job inventory missing or truncated")
        return jobs

    jobs = inventory("jobs", filter="latest")
    history = {}
    resolved = []
    for job in jobs:
        original = job
        version = int(attempt)
        # A copy's execution finished before the new job record was created.
        # Walk back only through identical, independently successful executions.
        while (
            version > 1
            and original.get("run_attempt") == version
            and original.get("status") == "completed"
            and original.get("conclusion") == "success"
            and str(original.get("run_id")) == str(run)
            and original.get("completed_at")
            and original.get("created_at")
            and datetime.fromisoformat(original["completed_at"])
            < datetime.fromisoformat(original["created_at"])
        ):
            version -= 1
            if version not in history:
                history[version] = inventory(f"attempts/{version}/jobs")
            (prior,) = [j for j in history[version] if j.get("name") == job["name"]]
            fields = (
                "run_id",
                "head_sha",
                "status",
                "conclusion",
                "runner_id",
                "started_at",
                "completed_at",
                "steps",
            )
            if (
                prior.get("run_attempt") != version
                or not prior.get("created_at")
                or any(
                    not job.get(field) or job[field] != prior.get(field)
                    for field in fields
                )
            ):
                raise ValueError("Unverified retained job execution")
            original = prior
        resolved.append(original)
    # Reusable workflow job names include the caller. Match the complete
    # names above before projecting only the combined validation jobs.
    if os.environ.get("CI_COMBINED") == "true":
        prefix = (
            "Validate staging / "
            if os.environ.get("GITHUB_REF") == "refs/heads/staging"
            else "Validate combined main / "
        )
        resolved = [
            dict(job, name=job["name"].removeprefix(prefix))
            for job in resolved
            if job["name"].startswith(prefix)
        ]
        if not resolved or len({job["name"] for job in resolved}) != len(resolved):
            raise ValueError("Missing or duplicate combined validation jobs")
    return dict(jobs=resolved, total_count=len(resolved))


if __name__ == "__main__":
    print(
        json.dumps(
            execution_jobs(
                os.environ["GITHUB_REPOSITORY"],
                os.environ["GITHUB_RUN_ID"],
                os.environ["GITHUB_RUN_ATTEMPT"],
                actions,
            )
        )
    )
