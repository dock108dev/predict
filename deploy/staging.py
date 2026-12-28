"""Admin-side staging launcher. Run an independently reviewed copy with python3 -I."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tarfile
import tempfile
from uuid import uuid4
from zipfile import ZipFile

REPO = "dock108dev/predict"
MAIN = "4303a277962d44d8a42cabf09aac87b93aa53432"
MERGED = "1441cc3a014b8fe6bab8d11a9444889f8feab72b"
STAGED = "7e9664c1c161357d639acd1451b908d2c8bfb876"
ROLES = ("web", "collector", "archive")
HERE = Path(__file__).resolve().parent
TRUSTED = (
    ".github",
    "deploy",
    "scripts/ci",
    "scripts/check-ci",
    "Dockerfile",
    ".dockerignore",
    "pyproject.toml",
    "uv.lock",
    "requirements-ci.txt",
    "requirements-browser.txt",
    "app/storage/migrations",
)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def git(*args):
    return subprocess.check_output(["git", *args])


def revision(ref):
    return git("rev-parse", "--verify", ref).decode().strip()


def api(endpoint):
    return json.loads(
        subprocess.check_output(["gh", "api", "repos/" + REPO + "/" + endpoint])
    )


def verify_tips(sha, main=MAIN, *, promote=False):
    tips = {"main": main}
    if promote:
        # The installed commit is pinned and verified against the host manifest.
        # Its merged branch no longer exists.
        require(sha == STAGED, "Unexpected staging incumbent")
    else:
        tips["staging"] = sha
    for name, expected in tips.items():
        result = api("git/ref/heads/" + name)
        require(
            result["ref"] == "refs/heads/" + name
            and result["object"]["type"] == "commit"
            and result["object"]["sha"] == expected,
            "Branch moved: " + name,
        )


def verify_source(trust, sha, incumbent, *, promote=False):
    for value in (trust, sha, incumbent):
        require(re.fullmatch("[a-f0-9]{40}", value), "Full revision required")
        require(revision(value + "^{commit}") == value, "Unknown revision")
    for a, b in ((MAIN, sha), (MAIN, incumbent), (incumbent, sha)):
        subprocess.run(["git", "merge-base", "--is-ancestor", a, b], check=True)
    for name in (
        "staging.py",
        "staging-host.py",
        "image-inputs.py",
        "managed-config.py",
    ):
        require(
            (HERE / name).read_bytes() == git("show", f"{trust}:deploy/{name}"),
            "Launcher differs from the reviewed trust revision",
        )
    if promote:
        require(incumbent == STAGED, "Unexpected staging incumbent")
        subprocess.run(["git", "merge-base", "--is-ancestor", MERGED, sha], check=True)
        # The merged staging tree is the compatibility boundary. Only the
        # two independently reviewed operator tools may differ inside it.
        subprocess.run(
            [
                "git",
                "diff",
                "--exit-code",
                "--quiet",
                MERGED,
                sha,
                "--",
                *TRUSTED,
                "app/collection/current_storage_policy.py",
                ":(exclude)deploy/staging.py",
                ":(exclude)deploy/staging-host.py",
            ],
            check=True,
        )
        for name in ("image-inputs.py", "managed-config.py"):
            require(
                (HERE / name).read_bytes() == git("show", f"{MERGED}:deploy/{name}"),
                "Changed deployment helper",
            )
        return
    # Never lift the deploy/configuration/validation logic out of the incoming image.
    subprocess.run(
        ["git", "diff", "--exit-code", "--quiet", trust, sha, "--", *TRUSTED],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "diff",
            "--exit-code",
            "--quiet",
            MAIN,
            sha,
            "--",
            "app/storage/migrations",
            "deploy/offsite",
            "deploy/release.sh",
            "deploy/predict.Caddyfile",
            "deploy/image-inputs.py",
        ],
        check=True,
    )


def verify_scan(sha, branch="staging"):
    # Successful analysis jobs can publish findings. Check the published
    # results for this exact push before either preflight or confirmation.
    scope = f"ref=refs%2Fheads%2F{branch}&tool_name=CodeQL"
    reports = api("code-scanning/analyses?" + scope + "&per_page=100")
    latest = {}
    for report in sorted(reports, key=lambda row: (row["created_at"], row["id"])):
        if (
            report["commit_sha"] == sha
            and report["ref"] == "refs/heads/" + branch
            and report["analysis_key"] == "dynamic/github-code-scanning/codeql:analyze"
            and report["tool"]["name"] == "CodeQL"
        ):
            latest[report["category"]] = report["error"]
    require(
        all(
            latest.get("/language:" + language) == ""
            for language in ("actions", "javascript-typescript", "python")
        ),
        "Missing published CodeQL analysis for selected revision",
    )
    require(
        api("code-scanning/alerts?" + scope + "&state=open&per_page=1") == [],
        "Open CodeQL findings on selected branch",
    )


def verify_run(run_id, sha, codeql=False, *, branch="staging"):
    release = branch == "main" and not codeql
    target = f"actions/runs/{run_id}"
    run = api(target)
    require(
        run["id"] == run_id
        and run["repository"]["full_name"] == REPO
        and run["head_repository"]["full_name"] == REPO
        and run["head_sha"] == sha
        and run["head_branch"] == branch
        and run["event"] == ("dynamic" if codeql else "push")
        and run["status"] == "completed"
        and run["conclusion"] == ("failure" if release else "success"),
        "Unexpected validation result at the selected revision",
    )
    if codeql:
        require(
            run["workflow_id"] == 358864193
            and run["name"] == "Push on " + branch
            and run["path"] == "dynamic/github-code-scanning/codeql",
            "Expected GitHub default CodeQL analysis",
        )
    elif release:
        require(
            run["workflow_id"] == 359646993
            and run["path"] == ".github/workflows/ci.yml"
            and run["name"] == "CI",
            "Unexpected main workflow",
        )
    else:
        require(
            run["path"] == ".github/workflows/staging.yml"
            and run["name"] == "Checked staging",
            "Unexpected staging workflow",
        )
    attempt = run["run_attempt"]
    jobs = api(f"{target}/attempts/{attempt}/jobs?per_page=100")
    names = {item["name"]: item["conclusion"] for item in jobs["jobs"]}
    require(
        0 < len(names) == len(jobs["jobs"]) == jobs["total_count"]
        and all(
            item["run_id"] == run_id
            and item["head_sha"] == sha
            and (codeql or item.get("run_attempt") == attempt)
            and item["status"] == "completed"
            for item in jobs["jobs"]
        ),
        "Incomplete or inconsistent validation jobs",
    )
    if codeql:
        require(
            all(status == "success" for status in names.values())
            and {
                "Analyze (actions)",
                "Analyze (javascript-typescript)",
                "Analyze (python)",
            }
            <= names.keys(),
            "Missing CodeQL languages",
        )
        verify_scan(sha, branch)
    elif release:
        verify_blocked_handoff(jobs["jobs"])
    else:
        required = {"Staging release checks", "Build staging images"}
        required.update(full_jobs("Validate staging"))
        require(
            required == {name for name, result in names.items() if result == "success"}
            and all(result in ("success", "skipped") for result in names.values()),
            "Missing required jobs or full rerun",
        )
    return attempt


def full_jobs(workflow):
    return {
        workflow + " / " + name
        for name in (
            "Validation result",
            "Source, security and package",
            "Offline checks",
            "Ordinary browser journey",
            "PostgreSQL storage / Storage result",
            *(f"Offline part ({i})" for i in range(1, 13)),
            *(
                f"PostgreSQL storage / SQL migrations and boards ({i})"
                for i in range(1, 5)
            ),
        )
    }


def verify_blocked_handoff(jobs):
    deploy = "Personal beta checks and deploy"
    names = {job["name"]: job["conclusion"] for job in jobs}
    expected = {
        "Verify PR validation or plan release checks": "success",
        "Prepare checked personal release": "success",
        "Exact release image advisories": "success",
        deploy: "failure",
    }
    focused = "Run focused release checks"
    combined = "Validate combined main"
    if names.get(focused) == "success":
        # Direct pushes run Full in this workflow instead of reusing a PR tree.
        expected[focused] = "success"
        expected.update(dict.fromkeys(full_jobs(combined), "success"))
        for optional in ("Supplemental PR SQL", "Combined application coverage"):
            key = combined + " / " + optional
            if key in names:
                expected[key] = "skipped"
    else:
        expected.update({focused: "skipped", combined: "skipped"})
    require(
        names == expected
        and [
            (j["name"], s["name"])
            for j in jobs
            for s in j["steps"]
            if s["conclusion"] not in ("success", "skipped")
        ]
        == [(deploy, "Hand off exact checked digests")],
        "Only a checked release blocked at handoff can be promoted",
    )


def read_artifact(artifacts, name, directory, members):
    matches = [item for item in artifacts if item["name"] == name]
    require(
        len(matches) == 1 and not matches[0]["expired"],
        "Missing or expired artifact " + name,
    )
    artifact = matches[0]
    archive = directory / (name + ".zip")
    with archive.open("xb") as stream:
        subprocess.run(
            ["gh", "api", f"repos/{REPO}/actions/artifacts/{artifact['id']}/zip"],
            check=True,
            stdout=stream,
        )
    with archive.open("rb") as stream:
        from hashlib import file_digest

        require(
            artifact["digest"] == "sha256:" + file_digest(stream, "sha256").hexdigest(),
            "Artifact integrity failure",
        )
    with ZipFile(archive) as data:
        result = {}
        for member in members:
            require(
                data.namelist().count(member) == 1,
                "Missing or duplicate artifact member",
            )
            if member == "roles.tar.gz":
                with data.open(member) as src, (directory / member).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            else:
                require(
                    data.getinfo(member).file_size <= 8 * 1024**2,
                    "Unexpected metadata size",
                )
                result[member] = data.read(member).decode().strip()
        return result


def verify_readiness(ready, branch, sha, run, attempt):
    require(
        ready["overall"] == "PASS"
        and not ready["errors"]
        and ready["ref"] == "refs/heads/" + branch
        and ready["event"] == "push"
        and ready["tested_sha"] == sha
        and ready["run_id"] == str(run)
        and ready["run_attempt"] == str(attempt)
        and ready["measurement"] == ready["supplemental_sql"] == "SKIPPED",
        "Readiness must match the run",
    )
    expected = {
        "ci-quality",
        "ci-browser",
        "ci-offline",
        *(f"storage-{i}" for i in range(1, 5)),
    }
    require(set(ready["evidence"]) == expected, "Missing Full evidence")
    for key, item in ready["evidence"].items():
        name = (
            key.replace("storage-", f"storage-{run}-{attempt}-")
            if key.startswith("storage-")
            else f"{key}-{run}-{attempt}"
        )
        require(
            item["status"] == "PASS"
            and item["attempt"] == attempt
            and item["artifact"] == name,
            "Mismatched evidence or partial retry",
        )


def verify_reports(ready, focused, sha, tree, run, attempt):
    verify_readiness(ready, "staging", sha, run, attempt)
    require(
        focused["overall"] == "PASS"
        and focused["tested_sha"] == sha
        and focused.get("run_id") == str(run)
        and focused.get("run_attempt") == str(attempt)
        and focused.get("schema") == 2,
        "Focused checks must match the run",
    )
    selected = focused["selection"]
    expected_paths = sorted(
        p.decode()
        for p in set(
            git(
                "log",
                "--format=",
                "--name-only",
                "--no-renames",
                "-m",
                "-z",
                f"{MAIN}..{sha}",
                "--",
            ).split(b"\0")
        )
        if p
    )
    require(
        selected["base"] == MAIN
        and selected["tree"] == tree
        and selected["paths"] == expected_paths,
        "Unexpected focused comparison",
    )
    # Full independently regenerated the selection and checked shared cases
    # against the same attempt's complete collection, results and replay.
    staging = ready.get("staging", {})
    required = selected.get("checks", [])
    require(
        staging.get("selection") == selected
        and staging.get("system_replay", {}).get("revision") == sha
        and required
        and required[0] == "proxy"
        and len(required) == len(set(required))
        and all(
            [row["name"] for row in rows] == required
            and all(row["status"] == "PASS" for row in rows)
            for rows in (focused["checks"], focused["evidence"])
        ),
        "Incomplete focused reports",
    )


def images(bundle, sha, tree, suffix, fingerprints):
    ids = bundle["ids"].splitlines()
    require(
        bundle["tree"] == tree
        and len(ids) == len(set(ids)) == 3
        and all(re.fullmatch("sha256:[a-f0-9]{64}", value) for value in ids)
        and bundle["inputs"].splitlines()
        == [f"{role} {fingerprints[role]}" for role in ROLES]
        and re.fullmatch(r"[a-f0-9]{64}  roles\.tar\.gz", bundle["checksum"]),
        "Image inputs, digests or tree mismatch",
    )
    return {
        role: dict(
            tag=f"predict-staging:{role}-{sha}-{suffix}",
            id=image_id,
            inputs=fingerprints[role],
        )
        for role, image_id in zip(ROLES, ids, strict=True)
    }


def bind_manifests(archive, roles, sha):
    """Bridge classic Docker config IDs to the installed OCI manifest IDs.

    Only parse the checked archive. Never unpack its paths into a host directory.
    The remote loader checks the same archive hash before loading any tag.
    """
    with tarfile.open(archive, "r:gz") as data:
        members = {}
        for member in data:
            require(member.name not in members, "Duplicate archive member")
            members[member.name] = member

        def read(name, digest=None):
            member = members.get(name)
            require(
                member and member.isfile() and member.size <= 2 * 1024**2,
                "Invalid OCI metadata",
            )
            raw = data.extractfile(member).read()
            require(
                digest is None or "sha256:" + sha256(raw).hexdigest() == digest,
                "OCI digest mismatch",
            )
            return json.loads(raw)

        def blob(descriptor):
            digest = descriptor["digest"]
            require(re.fullmatch("sha256:[a-f0-9]{64}", digest), "Invalid OCI digest")
            path = "blobs/sha256/" + digest[7:]
            value = read(path, digest)
            require(members[path].size == descriptor["size"], "OCI size mismatch")
            return value

        index = read("index.json")
        entries = index["manifests"]
        require(
            index["schemaVersion"] == 2 and len(entries) == len(roles),
            "Unexpected OCI role count",
        )
        bound = {}
        for role, identity in roles.items():
            tag = identity["tag"]
            matches = [
                entry
                for entry in entries
                if entry.get("annotations", {}).get("io.containerd.image.name")
                == "docker.io/library/" + tag
            ]
            require(len(matches) == 1, "Missing or ambiguous OCI image tag")
            descriptor = matches[0]
            require(
                descriptor["mediaType"] == "application/vnd.oci.image.manifest.v1+json",
                "Unexpected OCI type",
            )
            manifest = blob(descriptor)
            config = manifest["config"]
            require(
                manifest["schemaVersion"] == 2
                and identity["id"] in (config["digest"], descriptor["digest"]),
                "Build identity missing from OCI manifest",
            )
            image = blob(config)
            require(
                image["os"] == "linux" and image["architecture"] == "amd64",
                "Unexpected staging platform",
            )
            labels = image["config"]["Labels"]
            require(
                labels["dev.dock108.predict.role"] == role
                and labels["dev.dock108.predict.inputs"] == identity["inputs"]
                and labels["org.opencontainers.image.revision"] == sha,
                "Unexpected staging image labels",
            )
            bound[role] = dict(
                identity,
                build_id=identity["id"],
                config=config["digest"],
                id=descriptor["digest"],
            )
        require(
            len({x["id"] for x in bound.values()}) == len(roles), "Shared OCI manifest"
        )
        return bound


def registry_images(report, request, fingerprints, *, ready=None, focused=None):
    if ready is None:
        proof = report.get("pr_validation") or {}
        require(
            proof.get("sha") == request["main"]
            and proof.get("tree") == request["tree"]
            and proof.get("run")
            and proof.get("attempt")
            and proof.get("number")
            and "plan_id" not in report,
            "Missing or inconsistent PR validation",
        )
    else:
        verify_readiness(
            ready, "main", request["main"], request["run"], request["attempt"]
        )
        # The focused report shares the digest-verified ZIP with the release.
        require(
            "pr_validation" not in report
            and focused["schema"] == 1
            and focused["overall"] == "PASS"
            and focused["tested_sha"] == request["main"]
            and focused["run_id"] == str(request["run"])
            and re.fullmatch(r"[a-f0-9]{64}", report.get("plan_id", ""))
            and report["plan_id"] == focused["selection"]["plan_id"],
            "Missing or inconsistent main validation",
        )
    require(
        report["schema"] == 1
        and report["status"] == "PASS"
        and report["publication"] == "verified"
        and report["sha"] == request["main"]
        and report["run_id"] == str(request["run"])
        and report["run_attempt"] == str(request["attempt"])
        and report["mode"] == "deploy"
        and report["event"] == "push"
        and not report["publish_only"]
        and not report["schema_maintenance"]
        and not report["deployed"],
        "Prepared release does not match the checked main tree",
    )
    images = {}
    for image in report["images"]:
        role = image["role"]
        require(
            role in ROLES
            and role not in images
            and image["inputs"] == fingerprints[role]
            and re.fullmatch(
                r"ghcr\.io/dock108dev/predict@sha256:[a-f0-9]{64}", image["digest"]
            ),
            "Unexpected registry image",
        )
        images[role] = dict(tag=image["digest"], inputs=image["inputs"])
    require(
        len({i["tag"] for i in images.values()}) == len(ROLES),
        "Incomplete registry set",
    )
    return images


def qualify(args, directory):
    sha = args.candidate
    promote = args.action == "promote"
    verify_source(args.trusted, sha, args.incumbent, promote=promote)
    staging, main = (args.incumbent, sha) if promote else (sha, MAIN)
    verify_tips(staging, main, promote=promote)
    tree = revision(sha + "^{tree}")
    fingerprints = runpy.run_path(str(HERE / "image-inputs.py"))["fingerprints"]
    request = dict(
        main=main,
        staging=staging,
        tree=tree,
        incumbent=args.incumbent,
        reviewed_commit=revision(args.trusted + "^{commit}"),
        action=args.action,
        # Public job correlation ID. Only the separate live SSH challenge
        # under the host lock can authorize a handoff.
        nonce=uuid4().hex,
        main_inputs=fingerprints(git("ls-tree", "-rz", "--full-tree", main)),
    )
    if args.action == "rollback":
        require(args.incumbent != MAIN, "Main is already installed")
        return request
    require(args.run and args.codeql, "Specify push and CodeQL run IDs")
    branch = "main" if promote else "staging"
    attempt = verify_run(args.run, sha, branch=branch)
    analysis = verify_run(args.codeql, sha, codeql=True, branch=branch)
    suffix = f"{args.run}-{attempt}"
    inventory = api(f"actions/runs/{args.run}/artifacts?per_page=100")
    items = inventory["artifacts"]
    require(len(items) == inventory["total_count"], "Truncated artifact list")

    def report(name):
        return json.loads(
            read_artifact(items, name + "-" + suffix, directory, ["metrics.json"])[
                "metrics.json"
            ]
        )

    if promote:
        member = "release/metrics.json"
        # A direct push also retains the focused report in the prepared ZIP.
        direct = any(item["name"] == "ci-readiness-" + suffix for item in items)
        members = [member, "fast/metrics.json"] if direct else [member]
        prepared = read_artifact(
            items, "personal-prepared-" + suffix, directory, members
        )
        request.update(
            run=args.run, attempt=attempt, codeql=args.codeql, analysis=analysis
        )
        request["images"] = registry_images(
            json.loads(prepared[member]),
            request,
            request["main_inputs"],
            ready=report("ci-readiness") if direct else None,
            focused=json.loads(prepared["fast/metrics.json"]) if direct else None,
        )
        return request

    ready = report("ci-readiness")
    verify_reports(ready, report("staging-checks"), sha, tree, args.run, attempt)
    for row in ready["evidence"].values():
        require(
            sum(x["name"] == row["artifact"] and not x["expired"] for x in items) == 1,
            "Missing same-run evidence",
        )
    bundle = read_artifact(
        items,
        "staging-images-" + suffix,
        directory,
        ["inputs", "ids", "tree", "checksum", "roles.tar.gz"],
    )
    data = images(
        bundle,
        sha,
        tree,
        suffix,
        fingerprints(git("ls-tree", "-rz", "--full-tree", sha)),
    )
    return request | dict(
        images=bind_manifests(directory / "roles.tar.gz", data, sha),
        checksum=bundle["checksum"].split()[0],
        run=args.run,
        attempt=attempt,
        codeql=args.codeql,
        analysis=analysis,
    )


def handoff(args, directory, request):
    files = ["staging-host.py", "managed-config.py"]
    for name in files:
        shutil.copyfile(HERE / name, directory / name)
    compose_ref = request["staging"] if request["action"] == "promote" else args.trusted
    for name, ref in (("main.yml", request["main"]), ("candidate.yml", compose_ref)):
        (directory / name).write_bytes(git("show", f"{ref}:deploy/compose.yml"))
        files.append(name)
    if request["action"] == "install":
        files.append("roles.tar.gz")
    request["files"] = {
        name: sha256((directory / name).read_bytes()).hexdigest()
        for name in files
        if name != "roles.tar.gz"
    }
    packet = json.dumps(request, sort_keys=True).encode()
    (directory / "request.json").write_bytes(packet)
    remote = "/srv/predict/.staging-" + request["nonce"]
    subprocess.run(["ssh", "contabo", "umask 077 && mkdir " + remote], check=True)
    subprocess.run(
        [
            "scp",
            "-q",
            *(str(directory / name) for name in [*files, "request.json"]),
            "contabo:" + remote + "/",
        ],
        check=True,
    )
    command = (
        f"cd {remote} && echo '{request['files']['staging-host.py']}  staging-host.py' | "
        "sha256sum --status -c - && exec python3 -I staging-host.py "
        + sha256(packet).hexdigest()
    )
    with subprocess.Popen(
        ["ssh", "contabo", command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        receipt = None
        try:
            for line in child.stdout:
                if line.startswith("READY "):
                    challenge = line.strip().split()[1]
                    require(
                        re.fullmatch("[a-f0-9]{64}", challenge), "Invalid host permit"
                    )
                    if request["action"] == "install":
                        require(
                            verify_run(args.run, args.candidate) == request["attempt"]
                            and verify_run(args.codeql, args.candidate, True)
                            == request["analysis"],
                            "Validation attempt changed",
                        )
                    if request["action"] == "promote":
                        require(
                            verify_run(args.run, args.candidate, branch="main")
                            == request["attempt"]
                            and verify_run(
                                args.codeql, args.candidate, True, branch="main"
                            )
                            == request["analysis"],
                            "Release attempt changed",
                        )
                    verify_tips(
                        request["staging"],
                        request["main"],
                        promote=request["action"] == "promote",
                    )
                    child.stdin.write(challenge + "\n")
                    child.stdin.flush()
                elif line.startswith("VERIFIED "):
                    require(receipt is None, "Duplicate receipt")
                    receipt = json.loads(line.split(" ", 1)[1])
                    print(line, end="", flush=True)
        finally:
            child.stdin.close()
        target = MAIN if request["action"] == "rollback" else args.candidate
        require(
            child.wait() == 0
            and receipt
            and receipt["nonce"] == request["nonce"]
            and receipt["revision"] == target
            and set(receipt["roles"]) == {*ROLES, "db"},
            "Handoff refused or uncertain. Inspect " + remote + "/log before retry",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "rollback", "promote"))
    for name in ("trusted", "candidate", "incumbent"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--run", type=int)
    parser.add_argument("--codeql", type=int)
    parser.add_argument(
        "--apply", action="store_true", help="Perform one guarded replacement"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        request = qualify(args, Path(temp))
        print(json.dumps(request, indent=2), flush=True)
        if args.apply:
            handoff(args, Path(temp), request)


if __name__ == "__main__":
    main()
