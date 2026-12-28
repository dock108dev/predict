"""Failure injections for the read-only build and root-owned staging transition."""

import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess

import pytest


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
    monkeypatch.setattr(
        launcher,
        "api",
        lambda path: (
            dict(jobs=jobs, total_count=len(jobs)) if "/jobs?" in path else run
        ),
    )
    assert launcher.verify_run(76, HEAD, True) == 1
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


@pytest.mark.parametrize(
    "missing", ["ci-offline", "ci-quality", "ci-browser", "storage-4"]
)
def test_missing_or_replayed_evidence_fails(monkeypatch, missing):
    monkeypatch.setattr(launcher, "git", lambda *args: b"app/example.py\0")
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
    rows = [
        dict(name=n, status="PASS", system_replay=dict(revision=HEAD))
        for n in ("portable", "browser", "postgres-1")
    ]
    focused = dict(
        overall="PASS",
        tested_sha=HEAD,
        checks=rows,
        evidence=rows,
        selection=dict(paths=["app/example.py"], base=launcher.MAIN, tree=TREE),
    )
    launcher.verify_reports(ready, focused, HEAD, TREE, 9, 2)
    ready["evidence"][missing]["attempt"] = 1
    with pytest.raises(ValueError, match="retry"):
        launcher.verify_reports(ready, focused, HEAD, TREE, 9, 2)
    del ready["evidence"][missing]
    with pytest.raises(ValueError, match="Missing Full"):
        launcher.verify_reports(ready, focused, HEAD, TREE, 9, 2)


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
