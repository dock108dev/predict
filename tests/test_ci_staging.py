"""Failure injections for the read-only build and root-owned staging transition."""

from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess

import pytest

from tests.ci_support import load


def load_tool(name):
    path = Path(__file__).resolve().parents[1] / "deploy" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


launcher = load_tool("staging")
host = load_tool("staging-host")
HEAD = "b" * 40
TREE = "c" * 40


def test_no_staging_secrets_and_no_automatic_replacement():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/staging.yml").read_text()
    assert "branches: [staging]" in workflow
    assert "uses: ./.github/workflows/full-validation.yml" in workflow
    assert "needs: [full, focused]" in workflow
    assert "python scripts/ci/staging_checks.py" in workflow
    assert workflow.count("persist-credentials: false") == 2
    assert not any(
        key in workflow
        for key in ("secrets.", "environment:", ": write", "ssh ", "docker push")
    )
    assert "refs/heads/main" in (root / ".github/workflows/ci.yml").read_text()
    assert (
        "PREDICT_EXCHANGE_WRITERS: ${PREDICT_EXCHANGE_WRITERS:-2}"
        in (root / "deploy/compose.yml").read_text()
    )


def test_gate_still_joins_discovery_and_reporting_after_either_fails(tmp_path):
    workflow = (
        Path(__file__).resolve().parents[1] / ".github/workflows/full-validation.yml"
    ).read_text()
    body = workflow.split("mkdir -p test-results/quality", 1)[1].split(
        'exit "$result"', 1
    )[0]
    for broken in ("none", "discovery", "test", "contract"):
        proc = subprocess.run(
            [
                "bash",
                "-e",
                "-c",
                """
          mkdir -p test-results/quality
          python() {
            case "$*" in
              *--collect-only*) step=discovery ;;
              *validate_contract*) step=contract ;;
              *--junitxml*) step=test ;;
              *) return 2 ;;
            esac
            echo "$step" >&2
            [[ $step != "$1_broken" ]]
          }
          """.replace("$1_broken", broken)
                + body
                + 'exit "$result"',
            ],
            cwd=tmp_path,
            text=True,
            capture_output=True,
        )
        assert sorted(proc.stderr.splitlines()) == ["contract", "discovery", "test"]
        assert (proc.returncode == 0) == (broken == "none")


def test_stale_candidate_or_main_is_refused(monkeypatch):
    refs = {"staging": HEAD, "main": launcher.MAIN}

    def ref(path):
        branch = path.split("/")[-1]
        return {
            "ref": "refs/heads/" + branch,
            "object": {"type": "commit", "sha": refs[branch]},
        }

    monkeypatch.setattr(launcher, "api", ref)
    launcher.verify_tips(HEAD)
    for branch in refs:
        with monkeypatch.context() as patch:
            patch.setitem(refs, branch, TREE)
            with pytest.raises(ValueError, match="moved"):
                launcher.verify_tips(HEAD)


def test_main_handoff_uses_pinned_installed_commit_after_branch_retirement(monkeypatch):
    def ref(path):
        assert path == "git/ref/heads/main"
        return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": HEAD}}

    monkeypatch.setattr(launcher, "api", ref)
    launcher.verify_tips(launcher.STAGED, HEAD, promote=True)
    with pytest.raises(ValueError, match="moved"):
        launcher.verify_tips(launcher.STAGED, TREE, promote=True)
    with pytest.raises(ValueError, match="incumbent"):
        launcher.verify_tips(TREE, HEAD, promote=True)


def test_codeql_requires_matching_successful_push_and_all_languages(monkeypatch):
    run = dict(
        id=76,
        repository=dict(full_name=launcher.REPO),
        head_repository=dict(full_name=launcher.REPO),
        head_sha=HEAD,
        head_branch="staging",
        event="dynamic",
        name="Push on staging",
        status="completed",
        conclusion="success",
        workflow_id=358864193,
        path="dynamic/github-code-scanning/codeql",
        run_attempt=1,
    )
    jobs = [
        dict(
            run_id=76,
            head_sha=HEAD,
            status="completed",
            name=f"Analyze ({lang})",
            conclusion="success",
        )
        for lang in ("python", "javascript-typescript", "actions")
    ]
    reports = [
        dict(
            commit_sha=HEAD,
            created_at="2026-01-01T00:00:00Z",
            id=1,
            ref="refs/heads/staging",
            analysis_key="dynamic/github-code-scanning/codeql:analyze",
            category="/language:" + lang,
            tool=dict(name="CodeQL"),
            error="",
        )
        for lang in ("python", "javascript-typescript", "actions")
    ]
    alerts = []

    def api(path):
        if path.startswith("code-scanning/"):
            assert "ref=refs%2Fheads%2Fstaging&tool_name=CodeQL" in path
            if path.startswith("code-scanning/alerts?"):
                assert "state=open" in path
                return alerts
            return reports
        return dict(jobs=jobs, total_count=len(jobs)) if "/jobs?" in path else run

    monkeypatch.setattr(launcher, "api", api)
    assert launcher.verify_run(76, HEAD, True) == 1
    alerts.append(dict(number=18))
    with pytest.raises(ValueError, match="Open CodeQL"):
        launcher.verify_run(76, HEAD, True)
    alerts.clear()
    reports.insert(0, dict(reports[0], id=2, error="failed"))
    with pytest.raises(ValueError, match="Missing published"):
        launcher.verify_run(76, HEAD, True)
    reports.pop(0)
    for field, value in (
        ("commit_sha", TREE),
        ("ref", "refs/heads/main"),
        ("error", "failed"),
    ):
        with monkeypatch.context() as patch:
            patch.setitem(reports[0], field, value)
            with pytest.raises(ValueError, match="Missing published"):
                launcher.verify_run(76, HEAD, True)
    for field, value in (
        ("head_branch", "main"),
        ("event", "pull_request"),
        ("event", "push"),
        ("name", "Push on main"),
        ("head_sha", TREE),
        ("conclusion", "failure"),
        ("workflow_id", 1),
    ):
        with monkeypatch.context() as patch:
            patch.setitem(run, field, value)
            with pytest.raises(ValueError):
                launcher.verify_run(76, HEAD, True)
    jobs[-1]["name"] = "Analyze (actions-disabled)"
    with pytest.raises(ValueError, match="CodeQL"):
        launcher.verify_run(76, HEAD, True)
    jobs.pop()
    with pytest.raises(ValueError, match="CodeQL"):
        launcher.verify_run(76, HEAD, True)


def readiness():
    ready = dict(
        overall="PASS",
        errors=[],
        ref="refs/heads/staging",
        event="push",
        tested_sha=HEAD,
        run_id="9",
        run_attempt="2",
        measurement="SKIPPED",
        supplemental_sql="SKIPPED",
        evidence={},
    )
    for name in (
        "ci-offline",
        "ci-quality",
        "ci-browser",
        *(f"storage-{i}" for i in range(1, 5)),
    ):
        artifact = (
            name.replace("storage-", "storage-9-2-")
            if name.startswith("storage")
            else name + "-9-2"
        )
        ready["evidence"][name] = dict(status="PASS", attempt=2, artifact=artifact)
    return ready


@pytest.mark.parametrize(
    "missing", ["ci-offline", "ci-quality", "ci-browser", "storage-4"]
)
def test_missing_or_replayed_evidence_fails(monkeypatch, missing):
    monkeypatch.setattr(launcher, "git", lambda *args: b"app/example.py\0")
    ready = readiness()
    selected = dict(
        paths=["app/example.py"],
        base=launcher.MAIN,
        tree=TREE,
        clients=["generated", "test_api.cjs"],
        supplemental_nodes=["tests/test_example.py::test_required"],
        checks=["proxy", "postgres-1", "postgres-2"],
    )
    ready["staging"] = dict(
        selection=deepcopy(selected), system_replay=dict(revision=HEAD)
    )
    rows = [dict(name=n, status="PASS") for n in selected["checks"]]
    focused = dict(
        schema=2,
        run_id="9",
        run_attempt="2",
        overall="PASS",
        tested_sha=HEAD,
        checks=rows,
        evidence=deepcopy(rows),
        selection=selected,
    )
    launcher.verify_reports(ready, focused, HEAD, TREE, 9, 2)
    for bad in (
        "paired-omission",
        "duplicate",
        "failed",
        "plan",
        "stale",
        "missing",
        "clients",
        "sql-nodes",
        "attempt",
    ):
        full, extra = deepcopy(ready), deepcopy(focused)
        if bad == "paired-omission":
            extra["checks"].pop()
            extra["evidence"].pop()
        elif bad == "duplicate":
            for key in ("checks", "evidence"):
                extra[key].append(rows[-1])
        elif bad == "failed":
            extra["evidence"][0]["status"] = "FAIL"
        elif bad == "plan":
            for key in ("checks", "evidence"):
                extra[key].pop()
            extra["selection"]["checks"].pop()
        elif bad == "stale":
            full["staging"]["system_replay"]["revision"] = TREE
        elif bad == "missing":
            del full["staging"]
        elif bad == "clients":
            extra["selection"]["clients"].pop()
        elif bad == "sql-nodes":
            extra["selection"]["supplemental_nodes"].pop()
        else:
            extra["run_attempt"] = "1"
        with pytest.raises(ValueError):
            launcher.verify_reports(full, extra, HEAD, TREE, 9, 2)
    ready["evidence"][missing]["attempt"] = 1
    with pytest.raises(ValueError, match="retry"):
        launcher.verify_reports(ready, focused, HEAD, TREE, 9, 2)
    del ready["evidence"][missing]
    with pytest.raises(ValueError, match="Missing Full"):
        launcher.verify_reports(ready, focused, HEAD, TREE, 9, 2)


def test_staging_keeps_full_module_when_only_two_cases_are_registered():
    stage = load("staging_checks")
    module = "tests/test_latest_board_sql.py"
    shared = "tests/test_result_dependencies_sql.py"
    chosen = dict(
        paths=["tests/example.py"],
        fallback=True,
        browser=["browser_tests/test_system_replay.py"],
        commands=[
            ("clients", ["clients.py"]),
            ("portable", ["pytest", "tests/test_ci_staging.py"]),
            (
                "postgres",
                ["postgres.py", "--report-dir", "original", "--tests", shared, module],
            ),
        ],
    )
    before = deepcopy(chosen)
    selection, jobs = stage.obligations(chosen, launcher.MAIN, TREE)
    assert chosen == before
    assert selection["shared"]["postgres"] == [shared]
    assert selection["supplemental_sql"] == [module]
    assert selection["clients"][0] == "generated"
    assert (
        "browser_tests/test_system_replay.py::test_sgo_source_to_screen"
        in selection["shared"]["browser"]
    )
    assert selection["checks"] == ["proxy", "postgres"]
    assert jobs[0][1] == ["bash", "deploy/smoke-proxy.sh"]
    assert jobs[1][1][-2:] == ["--tests", module]
    chosen["commands"][-1][1].pop()
    selection, jobs = stage.obligations(chosen, launcher.MAIN, TREE)
    assert [name for name, _ in jobs] == selection["checks"] == ["proxy"]
    assert selection["supplemental_sql"] == []


def test_staging_reuse_requires_exact_owner_and_nonoptional_case():
    stage = load("staging_checks")
    portable = "tests/test_mixed.py"
    sql = portable + "::Database"
    browser = "browser_tests/test_system_replay.py::test_sgo_source_to_screen"
    obligations = dict(
        shared=dict(portable=[portable], postgres=[sql], browser=[browser]),
        excluded=[sql],
        supplemental_sql=["tests/test_extra.py"],
    )
    required = sql + "::test_execution[0]"
    nodes = {
        portable + "::test_portable": "portable",
        required: "postgres",
        browser: "browser-sql",
        "tests/test_extra.py::test_extra[1]": "da-separation",
    }
    assert stage.verify_coverage(obligations, nodes, {}) == [
        "tests/test_extra.py::test_extra[1]"
    ]
    for owner in ("deferred", "da-separation", "archival", "portable"):
        with pytest.raises(ValueError, match="does not own"):
            stage.verify_coverage(obligations, dict(nodes, **{required: owner}), {})
    with pytest.raises(ValueError, match="Missing required"):
        stage.verify_coverage(obligations, nodes, {required: "optional"})
    with pytest.raises(ValueError, match="Missing required"):
        stage.verify_coverage(
            obligations, {k: v for k, v in nodes.items() if k != browser}, {}
        )
    with pytest.raises(ValueError, match="current attempt"):
        stage.verified_selection(None, {"ci-browser": {"attempt": 1}}, HEAD, "2")


def test_staging_rejects_old_parts_inside_fresh_offline_report(tmp_path):
    stage = load("staging_checks")
    fresh = {"ci-offline": dict(attempt=2, artifact="offline")}
    offline = tmp_path / "offline"
    offline.mkdir()
    for versions in ([2] * 11 + [1], [2] * 11, [2] * 11 + [2.0]):
        (offline / "part-attempts.json").write_text(json.dumps(versions))
        with pytest.raises(ValueError, match="every offline part"):
            stage.verified_selection(tmp_path, fresh, HEAD, "2")


def test_staging_proxy_failure_blocks_even_without_extra_sql(tmp_path, monkeypatch):
    stage = load("staging_checks")
    output = tmp_path / "staging"
    monkeypatch.setattr(stage, "OUTPUT", output)
    monkeypatch.setattr(
        stage,
        "comparison",
        lambda: (
            dict(shared={}, checks=["proxy"]),
            [("proxy", ["bash", "-c", "exit 8"])],
        ),
    )
    for name, value in (
        ("GITHUB_SHA", HEAD),
        ("GITHUB_RUN_ID", "9"),
        ("GITHUB_RUN_ATTEMPT", "2"),
    ):
        monkeypatch.setenv(name, value)
    assert stage.main() != 0
    report = json.loads((output / "metrics.json").read_text())
    assert report["overall"] == "FAIL"
    assert report["checks"][0]["returncode"] == 8
    assert not report["evidence"]


def test_image_role_input_tree_and_id_are_bound(monkeypatch):
    fingerprints = {
        role: char * 64 for role, char in zip(launcher.ROLES, "abc", strict=True)
    }
    bundle = dict(
        ids="\n".join("sha256:" + c * 64 for c in "def"),
        tree=TREE,
        inputs="\n".join(f"{role} {key}" for role, key in fingerprints.items()),
        checksum="e" * 64 + "  roles.tar.gz",
    )
    images = launcher.images(bundle, HEAD, TREE, "9-2", fingerprints)

    def image(*args):
        role = next(key for key, value in images.items() if value["tag"] == args[-1])
        return json.dumps(
            [
                dict(
                    Id="sha256:" + "def"[launcher.ROLES.index(role)] * 64,
                    Config=dict(
                        Labels={
                            "dev.dock108.predict.role": role,
                            "dev.dock108.predict.inputs": fingerprints[role],
                            "org.opencontainers.image.revision": HEAD,
                        }
                    ),
                )
            ]
        )

    monkeypatch.setattr(host, "docker", image)
    host.inspect(dict(sha=HEAD, images=images))
    images["web"]["id"] = images["collector"]["id"]
    with pytest.raises(ValueError, match="identity"):
        host.inspect(dict(sha=HEAD, images=images))
    for key, value in (
        ("tree", HEAD),
        ("ids", bundle["ids"].splitlines()[0]),
        ("inputs", "web wrong"),
    ):
        with pytest.raises(ValueError):
            launcher.images(bundle | {key: value}, HEAD, TREE, "9-2", fingerprints)


def test_pending_money_study_ownership_and_rollback_limits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = Path("state/predict-odds/sportsgameodds-ledger.sqlite3")
    path.parent.mkdir(parents=True)
    snapshot = dict(
        owner=1, controls=[False, ["novig"]], pending=False, board=0, size=0, logical=0
    )
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE sgo_object_reservation(status text)")
        conn.execute("CREATE TABLE sgo_working_publication(singleton integer)")
        conn.execute("INSERT INTO sgo_object_reservation VALUES ('interrupted')")
        conn.commit()
        host.safe(snapshot, 1, dict(sha=HEAD))
        for values in (
            dict(owner=0),
            dict(owner=2),
            dict(pending=True),
            dict(logical=384 * 1024**2),
            dict(board=512 * 1024**2),
        ):
            with pytest.raises(ValueError):
                host.safe(snapshot | values, 1, dict(sha=launcher.MAIN))
        conn.execute("INSERT INTO sgo_working_publication VALUES (1)")
        conn.commit()
        assert not host.paid_idle(drain=True)
        assert (
            host.paid_idle()
        )  # settled page is independently recoverable after shutdown
        for status in ("overrun", "unexpected"):
            conn.execute("INSERT INTO sgo_object_reservation VALUES (?)", (status,))
            conn.commit()
            assert not host.paid_idle()
            conn.execute("DELETE FROM sgo_object_reservation WHERE status=?", (status,))
        conn.execute("INSERT INTO sgo_object_reservation VALUES ('held')")
        conn.commit()
        with pytest.raises(ValueError, match="paid"):
            host.safe(snapshot, 1, dict(sha=HEAD))
        assert conn.execute("SELECT status FROM sgo_object_reservation").fetchall() == [
            ("interrupted",),
            ("held",),
        ]


def test_two_installs_rollback_and_startup_recovery(monkeypatch):
    sequence = []
    owner = [1]
    runtime = [dict(sha=launcher.MAIN)]
    snapshot = dict(
        controls=[False, ["novig"]], pending=False, logical=0, board=0, size=0
    )

    def fence(config):
        assert runtime[0] == config and owner == [1]
        owner[0] = 0
        sequence.append(("stop", config["sha"]))

    def start(config, controls, managed):
        assert owner == [0] and controls == snapshot["controls"]
        if config.get("broken"):
            raise ValueError("startup")
        sequence.append(("start", config["sha"]))
        owner[0] = 1
        runtime[0] = config

    monkeypatch.setattr(host, "state", lambda: snapshot | dict(owner=owner[0]))
    monkeypatch.setattr(host, "paid_idle", lambda: True)
    monkeypatch.setattr(host, "compose", lambda *a: "")
    monkeypatch.setattr(host, "verify_schema", lambda *a: None)
    monkeypatch.setattr(host, "fence", fence)
    monkeypatch.setattr(host, "start", start)
    monkeypatch.setattr(
        host, "publish", lambda config, _: sequence.append(("publish", config["sha"]))
    )
    managed = dict(atomic_write=None)
    for revision in (HEAD, TREE, launcher.MAIN, TREE):
        host.transition(runtime[0], dict(sha=revision), snapshot, managed)
        assert runtime[0]["sha"] == revision and owner == [1]
    with pytest.raises(ValueError, match="startup"):
        host.transition(runtime[0], dict(sha=HEAD, broken=True), snapshot, managed)
    assert runtime[0]["sha"] == TREE and owner == [1]
    assert [item[0] for item in sequence] == ["stop", "start", "publish"] * 5


def test_incompatible_migration_and_interrupted_launcher_refuse(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "compose", lambda *a: "1")
    with pytest.raises(ValueError, match="schema"):
        host.verify_schema({})
    monkeypatch.setattr(host, "JOB", tmp_path)
    monkeypatch.setattr(host.select, "select", lambda *args: ([], [], []))
    import io

    with pytest.raises(ValueError, match="interrupted"):
        host.permit({}, {}, "packet", io.StringIO())
    assert not (tmp_path / "consumed").exists()
    with pytest.raises(FileExistsError):
        host.permit({}, {}, "packet", io.StringIO())


def test_runner_config_and_host_manifest_must_resolve_to_one_checked_tag(tmp_path):
    from hashlib import sha256
    import io
    import tarfile

    path = tmp_path / "roles.tar.gz"
    tag = "predict-staging:web-candidate"
    files = {}

    def blob(body):
        data = json.dumps(body).encode()
        digest = sha256(data).hexdigest()
        files["blobs/sha256/" + digest] = data
        return {"digest": "sha256:" + digest, "size": len(data)}

    config = blob(
        {
            "architecture": "amd64",
            "os": "linux",
            "config": {
                "Labels": {
                    "dev.dock108.predict.role": "web",
                    "dev.dock108.predict.inputs": "a" * 64,
                    "org.opencontainers.image.revision": HEAD,
                }
            },
        }
    )
    manifest = blob({"schemaVersion": 2, "config": config})
    manifest.update(
        mediaType="application/vnd.oci.image.manifest.v1+json",
        annotations={"io.containerd.image.name": "docker.io/library/" + tag},
    )
    files["index.json"] = json.dumps(
        dict(schemaVersion=2, manifests=[manifest])
    ).encode()

    def save():
        with tarfile.open(path, "w:gz") as output:
            for name, data in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                output.addfile(member, io.BytesIO(data))

    save()
    for candidate in (config, manifest):
        item = {"id": candidate["digest"], "tag": tag, "inputs": "a" * 64}
        web = launcher.bind_manifests(path, {"web": item}, HEAD)["web"]
        assert web["id"] == manifest["digest"]
        assert web["config"] == config["digest"]
        assert web["build_id"] == item["id"]
    with pytest.raises(ValueError, match="Build identity"):
        launcher.bind_manifests(
            path, {"web": dict(item, id="sha256:" + "e" * 64)}, HEAD
        )
    with pytest.raises(ValueError, match="image tag"):
        launcher.bind_manifests(path, {"web": dict(item, tag="other")}, HEAD)
    with pytest.raises(ValueError, match="image labels"):
        launcher.bind_manifests(path, {"web": item}, "d" * 40)
    with pytest.raises(ValueError, match="image labels"):
        launcher.bind_manifests(path, {"web": dict(item, inputs="c" * 64)}, HEAD)
    files["blobs/sha256/" + config["digest"][7:]] += b" "
    save()
    with pytest.raises(ValueError, match="digest mismatch"):
        launcher.bind_manifests(path, {"web": item}, HEAD)


def test_host_refuses_a_second_operator_under_the_real_deploy_lock(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, Mock

    monkeypatch.chdir(tmp_path)
    job = tmp_path / ".staging-abc"
    job.mkdir()
    packet = job / "request.json"
    packet.write_text(json.dumps(dict(nonce="abc", files={})))
    # Only emulate the root-owned directory and descriptor setup. Use two
    # independent opens of the actual lock file in the disposable directory.
    directory = MagicMock(parent=None)
    directory.parent, directory.name = tmp_path, job.name
    directory.stat.return_value = SimpleNamespace(st_uid=0, st_mode=0o700)
    directory.__truediv__.side_effect = job.__truediv__
    monkeypatch.setattr(host, "ROOT", tmp_path)
    monkeypatch.setattr(host, "JOB", directory)
    monkeypatch.setattr(
        host, "sys", SimpleNamespace(argv=["host", host.digest(packet)])
    )
    monkeypatch.setattr(host, "os", Mock(geteuid=Mock(return_value=0), environ={}))
    monkeypatch.setattr(host, "signal", Mock())
    execute = Mock()
    monkeypatch.setattr(host, "execute", execute)
    with Path("deploy.lock").open("w") as held:
        host.fcntl.flock(held, host.fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            host.main()
    execute.assert_not_called()


@pytest.mark.parametrize("moved", [True, False])
@pytest.mark.parametrize("action", ["rollback", "promote"])
def test_lost_reply_never_implies_success_or_an_automatic_retry(
    tmp_path, monkeypatch, moved, action
):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, Mock

    command = MagicMock()
    child = command.Popen.return_value.__enter__.return_value
    child.stdout = ["READY " + "a" * 64 + "\n"]
    child.wait.return_value = 0  # A clean SSH exit without the receipt still fails.
    monkeypatch.setattr(launcher, "subprocess", command)
    monkeypatch.setattr(launcher, "git", lambda *_: b"compose")
    tips = Mock(side_effect=ValueError("Branch moved") if moved else None)
    monkeypatch.setattr(launcher, "verify_tips", tips)
    args = SimpleNamespace(trusted=HEAD, candidate=HEAD, run=1, codeql=2)
    promote = action == "promote"
    staging, main = (launcher.STAGED, HEAD) if promote else (HEAD, launcher.MAIN)
    monkeypatch.setattr(launcher, "verify_run", Mock(return_value=1))
    request = dict(
        action=action, nonce="abc", main=main, staging=staging, attempt=1, analysis=1
    )
    with pytest.raises(ValueError, match="Branch moved" if moved else "uncertain"):
        launcher.handoff(args, tmp_path, request)
    tips.assert_called_once_with(staging, main, promote=promote)
    assert child.stdin.write.call_count == (0 if moved else 1)
    command.Popen.assert_called_once()


def test_only_checked_main_with_one_handoff_failure_is_admissible():
    jobs = [
        dict(name=name, conclusion=result, steps=[])
        for name, result in [
            ("Verify PR validation or plan release checks", "success"),
            ("Prepare checked personal release", "success"),
            ("Exact release image advisories", "success"),
            ("Run focused release checks", "skipped"),
            ("Validate combined main", "skipped"),
            ("Personal beta checks and deploy", "failure"),
        ]
    ]
    jobs[-1]["steps"].append(
        dict(name="Hand off exact checked digests", conclusion="failure")
    )
    launcher.verify_blocked_handoff(jobs)
    direct = deepcopy(jobs[:4] + jobs[-1:])
    direct[3]["conclusion"] = "success"
    direct.extend(
        dict(name=name, conclusion="success", steps=[])
        for name in launcher.full_jobs("Validate combined main")
    )
    launcher.verify_blocked_handoff(direct)
    for missing in (
        "Run focused release checks",
        "Validate combined main / Validation result",
        "Validate combined main / Offline part (12)",
    ):
        with pytest.raises(ValueError):
            launcher.verify_blocked_handoff(
                [job for job in direct if job["name"] != missing]
            )
    for broken in (0, 1, 2):
        bad = deepcopy(jobs)
        bad[broken]["conclusion"] = "failure"
        with pytest.raises(ValueError):
            launcher.verify_blocked_handoff(bad)
    jobs[-1]["steps"][0]["name"] = "Set up job"
    with pytest.raises(ValueError):
        launcher.verify_blocked_handoff(jobs)


def test_registry_proof_and_engine_identity_are_bound(monkeypatch):
    inputs = {role: str(i) * 64 for i, role in enumerate(host.ROLES)}
    request = dict(main=HEAD, tree=TREE, run=34, attempt=2, main_inputs=inputs)
    report = dict(
        schema=1,
        sha=HEAD,
        pr_validation=dict(sha=HEAD, tree=TREE, run=1, attempt=1, number=2),
        status="PASS",
        publication="verified",
        run_id="34",
        run_attempt="2",
        event="push",
        mode="deploy",
        schema_maintenance=False,
        publish_only=False,
        deployed=False,
        images=[
            dict(
                role=role,
                inputs=value,
                digest="ghcr.io/dock108dev/predict@sha256:" + value,
            )
            for role, value in inputs.items()
        ],
    )
    for change in (
        dict(run_attempt="1"),
        dict(pr_validation=dict(report["pr_validation"], tree=HEAD)),
        dict(images=report["images"][:-1]),
        dict(images=report["images"] * 2),
        dict(images=[dict(report["images"][0], digest="predict:local")]),
        dict(images=[dict(report["images"][0], inputs="wrong")]),
    ):
        with pytest.raises(ValueError):
            launcher.registry_images(report | change, request, inputs)
    request["images"] = launcher.registry_images(report, request, inputs)
    # A direct push has no PR evidence. The Full and focused reports must
    # both match the prepared release, including the exact selection.
    direct = report | dict(plan_id="a" * 64, run_id="9")
    del direct["pr_validation"]
    run = request | dict(run=9)
    full = readiness() | dict(ref="refs/heads/main")
    fast = dict(
        schema=1,
        overall="PASS",
        run_id="9",
        tested_sha=HEAD,
        selection=dict(plan_id="a" * 64),
    )
    assert (
        launcher.registry_images(direct, run, inputs, ready=full, focused=fast)
        == request["images"]
    )
    for bad in (
        dict(tested_sha=TREE),
        dict(overall="FAIL"),
        dict(run_id="8"),
        dict(selection=dict(plan_id="b" * 64)),
    ):
        with pytest.raises(ValueError):
            launcher.registry_images(
                direct, run, inputs, ready=full, focused=fast | bad
            )
    for bad in (
        dict(ref="refs/heads/staging"),
        dict(run_attempt="1"),
        dict(evidence={}),
    ):
        with pytest.raises(ValueError):
            launcher.registry_images(
                direct, run, inputs, ready=full | bad, focused=fast
            )
    with pytest.raises(ValueError):
        launcher.registry_images(direct, run, inputs)
    local = {}
    for role, info in request["images"].items():
        local[info["tag"]] = dict(
            Id="local-" + role,
            RepoDigests=[info["tag"]],
            Config=dict(
                Labels={
                    "dev.dock108.predict.role": role,
                    "dev.dock108.predict.inputs": inputs[role],
                    "org.opencontainers.image.revision": HEAD,
                }
            ),
        )
    monkeypatch.setattr(host, "docker", lambda *cmd: json.dumps([local[cmd[-1]]]))
    target = host.registry_target(request)
    host.inspect(target)
    image = local[target["images"]["collector"]["tag"]]
    image["RepoDigests"] = []
    with pytest.raises(ValueError, match="digest"):
        host.registry_target(request)
    image["Config"]["Labels"]["dev.dock108.predict.role"] = "archive"
    with pytest.raises(ValueError, match="identity"):
        host.inspect(target)


def test_restore_requires_intact_guard_and_published_incumbent(tmp_path, monkeypatch):
    from hashlib import sha256

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(host, "JOB", tmp_path)
    host.CHANNEL.mkdir()
    Path("release.sh").write_bytes(host.BLOCK)
    original = b"original handler"
    monkeypatch.setattr(host, "GUARD", sha256(original).hexdigest())
    target = dict(sha=HEAD)
    host.ACTIVE.write_text(json.dumps(target))
    host.BARRIER.write_bytes(b"tampered")
    write = load_tool("managed-config").atomic_write
    with pytest.raises(ValueError):
        host.restore_authority(target, write)
    host.BARRIER.write_bytes(original)
    with pytest.raises(ValueError):
        host.restore_authority(dict(sha=TREE), write)
    assert Path("release.sh").read_bytes() == host.BLOCK
    host.restore_authority(target, write)
    assert not host.ACTIVE.exists() and Path("release.sh").read_bytes() == original
    assert json.loads(Path("promoted.json").read_text()) == target
