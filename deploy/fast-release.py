"""Cached image verification and personal deployment after candidate validation."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from threading import Lock


REPOSITORY = "ghcr.io/dock108dev/predict"
ROLES = ("web", "collector", "archive")
PREPARATION_BUDGET_SECONDS = 110
DIGEST = re.compile(re.escape(REPOSITORY) + r"@sha256:[a-f0-9]{64}")
REVISION = re.compile(r"[a-f0-9]{40}")
FINGERPRINT = re.compile(r"[a-f0-9]{64}")
MAINTENANCE_WARNINGS = {
    "Maintenance warning: could not queue the R2 upload; check the host timer.": "offsite_queue",
    "Maintenance warning: obsolete-image cleanup failed; the verified release remains installed.": "image_cleanup",
}
SSH_VARIABLES = ("SSH_HOST", "SSH_KEY", "SSH_KNOWN_HOSTS")
SCHEMA_MAINTENANCE_REQUIRED = (
    "Schema maintenance required; current services unchanged. "
    "Use the full maintenance release for backup and migration."
)
# Only early exits from release.sh, before any service change. A late
# schema change, rollback, disconnect or conflicting response needs readback.
FAST_REFUSALS = {
    "Staging evaluation in progress. Main handoff refused.": "staging_active",
    SCHEMA_MAINTENANCE_REQUIRED: "schema_pending",
    "Fast release could not verify the existing schema; current services unchanged.": "schema_unverified",
    "Collection continuity unavailable. No services changed. Keep the running owner and review the handoff or maintenance plan.": "collection_continuity",
    "Collection continuity unavailable. Reconcile running collector with collection-enabled.": "collection_continuity",
}


def remaining(started, *, now=None):
    return PREPARATION_BUDGET_SECONDS - (
        (time.time() if now is None else now) - started
    )


def require_time(started, minimum, stage):
    if remaining(started) < minimum:
        raise RuntimeError(
            "Release preparation budget has insufficient time for "
            + stage
            + "; existing server was not changed"
        )


def image_digest(values):
    matches = {value for value in values if DIGEST.fullmatch(value)}
    if len(matches) != 1:
        raise ValueError("A role must have exactly one verified repository digest")
    return matches.pop()


def registry_failure(details, reference):
    """Classify Docker failures without retaining arbitrary registry text."""
    message = details.lower()
    if re.search(
        r"unauthorized|forbidden|denied|authentication|no basic auth|\b(401|403)\b",
        message,
    ):
        return "authentication"
    if re.search(r"too many requests|\b429\b|toomanyrequests", message):
        return "rate_limit"
    if re.search(
        r"unavailable|timeout|timed out|connection refused|no such host|\b5\d\d\b",
        message,
    ):
        return "unavailable"
    if re.search(r"unknown blob|blob[ _]unknown|blob upload unknown", message):
        return "missing_blob"
    if re.search(r"connection reset by peer|unexpected eof|broken pipe", message):
        return "interrupted"
    if (
        "manifest unknown" in message
        or "manifest_unknown" in message
        or (reference and message.strip().endswith(reference + ": not found"))
    ):
        return "missing_manifest"
    return "unknown"


def build_failure(details):
    """Identify a failed BuildKit step without exporting commands or log text."""
    message = details.lower()
    if "no space left on device" in message:
        return "disk_full"
    if "failed to compute cache key" in message or "failed to calculate checksum" in message:
        return "build_context"
    if "failed to resolve source metadata" in message:
        return "base_image"
    if "unable to select packages" in message or "breaks: world[" in message:
        return "alpine_resolution"
    # Earlier successful steps can also appear in the log. Match the failing
    # command in BuildKit's final summary, not any mention of a package.
    failure = message.rpartition("failed to solve:")[2]
    if "packages.sh" in failure or "apk add" in failure:
        return "alpine_packages"
    if "uv sync" in failure:
        return "python_dependencies"
    return "unknown"


def check_role_digests(images):
    if len({image["digest"] for image in images}) != len(ROLES):
        raise ValueError("Each checked role requires a distinct image digest")


class Release:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.started = int(os.environ.get("PREDICT_CICD_STARTED", time.time()))
        self.sha = os.environ["RELEASE_SHA"]
        self.mode = os.environ.get("RELEASE_MODE")
        event = os.environ.get("GITHUB_EVENT_NAME")
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
        if (
            os.environ.get("GITHUB_REF") != "refs/heads/main"
            or not REVISION.fullmatch(self.sha)
            or not re.fullmatch(r"[1-9][0-9]*", run_id)
            or not re.fullmatch(r"[1-9][0-9]*", attempt)
            or self.mode not in ("publish-only", "deploy", "maintenance")
            or event not in ("push", "workflow_dispatch")
            or (event == "push" and self.mode != "deploy")
            or "RELEASE_PUBLISH_ONLY" in os.environ
            or "RELEASE_SCHEMA_MAINTENANCE" in os.environ
        ):
            raise ValueError("Expected an explicit publication or deployment mode on main")
        self.publish_only = self.mode == "publish-only"
        self.schema_maintenance = self.mode == "maintenance"
        self.phases = {}
        self.previous_cache = {}
        self.package_lock = Lock()
        self.registry_events = {role: [] for role in ROLES}
        self.result = dict(
            schema=1,
            sha=self.sha,
            run_id=run_id,
            run_attempt=attempt,
            event=event,
            mode=self.mode,
            publish_only=self.publish_only,
            schema_maintenance=self.schema_maintenance,
            status="FAIL",
            deployed=False,
            phases=self.phases,
            registry=self.registry_events,
        )

    def run(self, command, *, name, env=None, stdin=None, check=True, cwd=None):
        process_env = {
            key: value
            for key, value in (os.environ if env is None else env).items()
            if key not in SSH_VARIABLES
        }
        if name != "main-tip":
            process_env.pop("GH_TOKEN", None)
        log = self.directory / (name + ".log")
        timeout = None
        if not self.schema_maintenance and name != "server-release":
            timeout = remaining(self.started)
            if timeout <= 0:
                raise RuntimeError(
                    "Release preparation budget exhausted before " + name
                )
        with log.open("ab") as errors:
            process = subprocess.run(
                command,
                input=stdin,
                stdout=subprocess.PIPE,
                stderr=errors,
                env=process_env,
                cwd=cwd,
                timeout=timeout,
                text=True,
            )
        if (name == "focused-checks" or name.endswith("-build")) and process.stdout:
            with log.open("a") as output:
                output.write(process.stdout)
        if check and process.returncode:
            self.failed(name, process.returncode)
        return process

    def failed(self, name, returncode):
        log = self.directory / (name + ".log")
        output = log.read_text(errors="replace")
        details = output[-12000:]
        if name == "registry-login":
            self.result["registry_login"] = registry_failure(details, "")
            raise RuntimeError("Registry login failed: " + self.result["registry_login"])
        if name.endswith(("-identity", "-restore-cache", "-build")):
            role, operation = name.split("-", 1)
            outcome = (
                build_failure(details) if operation == "build" else registry_failure(details, "")
            )
            self.registry_events[role].append(
                dict(stage=operation, operation="docker", result=outcome)
            )
            raise RuntimeError(name + " failed: " + outcome)
        if name == "server-release" and not self.schema_maintenance and returncode == 1:
            lines = output.splitlines()
            if (
                lines and lines[-1] in FAST_REFUSALS
                and not any(
                    line.startswith(("PREDICT_", "Maintenance warning:"))
                    or line in FAST_REFUSALS
                    for line in lines[:-1]
                )
            ):
                if (FAST_REFUSALS[lines[-1]] == "collection_continuity" and
                        "Collector lacks drain support. Install the first capable image in a one-time maintenance window." in lines):
                    self.result["collector_drain_unavailable"] = True
                self.result.update(
                    refusal=FAST_REFUSALS[lines[-1]],
                    handoff_uncertain=False,
                    maintenance_required=lines[-1] == SCHEMA_MAINTENANCE_REQUIRED,
                )
        raise RuntimeError(name + " failed with exit " + str(returncode))

    def phase(self, name, fn):
        start = time.monotonic()
        print("Starting " + name, flush=True)
        try:
            return fn()
        except Exception:
            self.result.setdefault("failed_stage", name)
            raise
        finally:
            self.phases[name] = round(time.monotonic() - start, 3)
            print(name + " took " + str(self.phases[name]) + " seconds", flush=True)

    def current(self):
        tip = self.run(
            [
                "gh",
                "api",
                "repos/" + os.environ["GITHUB_REPOSITORY"] + "/git/ref/heads/main",
                "--jq",
                ".object.sha",
            ],
            name="main-tip",
        ).stdout.strip()
        if not REVISION.fullmatch(tip):
            raise ValueError("GitHub did not return a valid main revision")
        return tip == self.sha

    def verify_checkout(self):
        if not REVISION.fullmatch(self.sha):
            raise ValueError("Exact release SHA required")
        actual = self.run(["git", "rev-parse", "HEAD"], name="checkout").stdout.strip()
        if actual != self.sha:
            raise ValueError("Checkout does not match the checked release SHA")

    def inputs(self):
        output = self.run(
            [sys.executable, "deploy/image-inputs.py"], name="image-inputs"
        ).stdout
        return dict(line.split() for line in output.splitlines())

    def check_pr_proof(self, proof):
        tree = self.run(["git", "rev-parse", "HEAD^{tree}"], name="release-tree").stdout.strip()
        if (
            os.environ.get("GITHUB_EVENT_NAME") != "push"
            or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("RELEASE_SELECTION")
            or set(proof) != {"sha", "tree", "base", "head", "tested", "run", "attempt", "number"}
            or proof.get("sha") != self.sha
            or proof.get("tree") != tree
            or not all(REVISION.fullmatch(proof.get(key, "")) for key in ("tree", "base", "head", "tested"))
            or not all(type(proof.get(key)) is int and proof[key] > 0 for key in ("run", "attempt", "number"))
        ):
            raise ValueError("Full validation proof differs from this main checkout")
        self.result["pr_validation"] = proof

    def checks(self):
        return self.run(["python", "scripts/ci/fast_checks.py"], name="focused-checks")

    def proxy(self):
        if not os.environ.get("CADDY_BIN"):
            raise ValueError("Release requires the pinned replay proxy")
        self.run(["bash", "deploy/smoke-proxy.sh"], name="private-proxy")

    def registry(self, role, stage, action, ref):
        name = role + "-" + stage
        event = {"stage": stage, "operation": action, "result": "failed"}
        self.registry_events[role].append(event)
        try:
            process = self.run(["docker", action, ref], name=name, check=False)
        except subprocess.TimeoutExpired:
            event["result"] = "timeout"
            raise
        outcome = "ok"
        if process.returncode:
            errors = (self.directory / (name + ".log")).read_text(errors="replace")
            outcome = registry_failure(process.stdout + "\n" + errors, ref)
        event["result"] = outcome
        return outcome

    def lookup(self, role, stage, ref):
        outcome = self.registry(role, stage, "pull", ref)
        if outcome not in ("ok", "missing_manifest"):
            raise RuntimeError(f"{role} {stage} failed: {outcome}")
        return outcome == "ok"

    def identity(self, role, ref):
        fields = (
            self.run(
                [
                    "docker",
                    "image",
                    "inspect",
                    "--format",
                    '{{.Id}} {{index .Config.Labels "dev.dock108.predict.role"}} '
                    '{{index .Config.Labels "dev.dock108.predict.inputs"}} {{json .RepoDigests}}',
                    ref,
                ],
                name=role + "-identity",
            )
            .stdout.strip()
            .split(maxsplit=3)
        )
        if (
            len(fields) != 4
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", fields[0])
            or fields[1] != role
            or not FINGERPRINT.fullmatch(fields[2])
        ):
            raise ValueError(role + " image identity mismatch")
        return fields[0], fields[2], json.loads(fields[3]) or []

    def cache_identity(self, role, ref):
        local_id, inputs, digests = self.identity(role, ref)
        return local_id, inputs, image_digest(digests)

    def inspect(self, image, ref, *, published=False):
        role = image["role"]
        local_id, inputs, digests = self.identity(role, ref)
        if inputs != image["inputs"] or local_id != image.get("image_id", local_id):
            raise ValueError(role + " image identity mismatch")
        if not published:
            return local_id
        digest = image_digest(digests)
        if digest != image.get("digest", digest):
            raise ValueError(role + " published digest mismatch")
        self.registry_events[role].append(dict(stage="verified", digest=digest))
        return digest

    def prepare_packages(self):
        # Parallel misses share one acquisition, including its failure. No
        # Docker context may be read while another worker changes the files.
        with self.package_lock:
            if "alpine_packages" not in self.result:
                self.result["alpine_packages"] = "failed"
                process = self.run(
                    ["sh", "deploy/alpine/packages.sh"], name="alpine-packages", check=False
                )
                self.result["alpine_packages"] = {
                    0: "verified", 2: "download_failed", 3: "checksum_failed",
                }.get(process.returncode, "failed")
            if self.result["alpine_packages"] != "verified":
                raise RuntimeError("Locked Alpine packages unavailable")

    def build(self, role, fingerprint):
        if not FINGERPRINT.fullmatch(fingerprint):
            raise ValueError("Invalid role input fingerprint")
        tag = REPOSITORY + ":" + role + "-inputs-" + fingerprint
        cache = REPOSITORY + ":" + role + "-build-cache"
        hit = self.lookup(role, "lookup", tag)
        if not hit:
            if self.lookup(role, "cache", cache):
                self.previous_cache[role] = self.cache_identity(role, cache)
            self.prepare_packages()
            self.run(
                [
                    "docker",
                    "build",
                    "--progress=plain",
                    "--target",
                    role,
                    "--build-arg",
                    "BUILDKIT_INLINE_CACHE=1",
                    "--cache-from",
                    cache,
                    "--label",
                    "org.opencontainers.image.source=https://github.com/dock108dev/predict",
                    "--label",
                    "org.opencontainers.image.revision=" + self.sha,
                    "--label",
                    "dev.dock108.predict.role=" + role,
                    "--label",
                    "dev.dock108.predict.inputs=" + fingerprint,
                    "-t",
                    tag,
                    "-t",
                    cache,
                    ".",
                ],
                name=role + "-build",
            )
        image = dict(role=role, tag=tag, cache=cache, inputs=fingerprint, cache_hit=hit)
        image["image_id"] = self.inspect(image, tag)
        return image

    def publish(self, image, target, *, retry=False):
        role, ref = image["role"], image[target]
        # A lost reply may hide a committed write. Check the tag before retrying.
        present = image["cache_hit"] or (
            retry and self.lookup(role, target + "-recheck", ref)
        )
        if present and target == "cache":
            # Pulling the old cache moved our local alias. Restore it only for
            # the exact prior cache, never for another writer's image.
            prior = self.previous_cache.get(role)
            if (
                prior
                and prior[0] != image["image_id"]
                and prior == self.cache_identity(role, ref)
            ):
                self.run(
                    ["docker", "tag", image["image_id"], ref],
                    name=role + "-restore-cache",
                )
                present = False
        if not present:
            self.inspect(image, ref)
            stage = target + ("-retry" if retry else "-push")
            outcome = self.registry(role, stage, "push", ref)
            if not retry and outcome in ("missing_blob", "interrupted"):
                return None
            if outcome != "ok":
                raise RuntimeError(f"{role} {stage} failed: {outcome}")
            if not self.lookup(role, target + "-readback", ref):
                raise RuntimeError(
                    f"{role} {target} absent after successful publication"
                )
        digest = self.inspect(image, ref, published=True)
        return dict(image, digest=digest)

    def verify_remote(self, image):
        """Check GHCR directly. A local Docker pull can reuse every layer."""
        # Only the preparation runner has the locked HTTP client installed.
        import httpx

        role = image["role"]
        event = dict(stage="remote", result="failed", blobs=0)
        self.registry_events[role].append(event)

        def timeout():
            if self.schema_maintenance:
                # Maintenance has no overall fast deadline. Bound each HTTP
                # operation just as generously as a full preparation.
                return PREPARATION_BUDGET_SECONDS
            seconds = remaining(self.started)
            if seconds <= 0:
                raise RuntimeError("Release preparation budget exhausted during readback")
            return seconds

        def require(response, missing):
            if response.status_code != 200:
                status = response.status_code
                event["result"] = {
                    401: "authentication", 403: "authentication", 404: missing,
                    429: "rate_limit",
                }.get(status, "unavailable" if status >= 500 else "unexpected_status")
                raise RuntimeError(f"{role} remote readback failed: {event['result']}")

        # Never follow a registry redirect with the runner credential. The
        # exchanged token only asks for pull access to Predict.
        try:
            with httpx.Client(base_url="https://ghcr.io", trust_env=False, follow_redirects=False) as client:
                auth = client.get(
                    "/token?service=ghcr.io&scope=repository:dock108dev/predict:pull",
                    auth=(os.environ["GITHUB_ACTOR"], os.environ["GH_TOKEN"]),
                    timeout=timeout(),
                )
                require(auth, "authentication")
                token = auth.json()["token"]
                if not isinstance(token, str) or not token:
                    raise ValueError
                client.headers["Authorization"] = "Bearer " + token
                pin = image["digest"].split("@")[1]
                response = client.get(
                    "/v2/dock108dev/predict/manifests/" + pin,
                    headers={"Accept": "application/vnd.docker.distribution.manifest.v2+json, "
                                       "application/vnd.oci.image.manifest.v1+json"},
                    timeout=timeout(),
                )
                require(response, "missing_manifest")
                if "sha256:" + sha256(response.content).hexdigest() != pin:
                    raise ValueError
                manifest = response.json()
                config = manifest["config"]
                if manifest["schemaVersion"] != 2 or not isinstance(manifest["layers"], list):
                    raise ValueError
                # Docker's classic store identifies the config. Its containerd
                # store may instead return the manifest ID for the same image.
                if image["image_id"] not in (config["digest"], pin):
                    raise ValueError
                for part in [config, *manifest["layers"]]:
                    digest = part["digest"]
                    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
                        raise ValueError
                    blob = client.head("/v2/dock108dev/predict/blobs/" + digest, timeout=timeout())
                    require(blob, "missing_blob")
                    if (blob.headers["Docker-Content-Digest"] != digest
                            or int(blob.headers["Content-Length"]) != part["size"]):
                        raise ValueError
                    event["blobs"] += 1
        except httpx.HTTPError:
            event["result"] = "unavailable"
            raise RuntimeError(role + " registry readback unavailable") from None
        except (KeyError, TypeError, ValueError):
            event["result"] = "invalid_identity"
            raise ValueError(role + " invalid registry response or image identity") from None
        event["result"] = "ok"

    def publish_all(self, pool, images):
        def wave(batch, target):
            results = list(pool.map(lambda item: self.publish(item, target), batch))
            # Drain parallel uploads before serial recovery. A fatal error in
            # any role ends this wave without another write.
            for index, result in enumerate(results):
                if result is None:
                    results[index] = self.publish(batch[index], target, retry=True)
            return results

        published = wave(images, "tag")
        wave([item for item in published if not item["cache_hit"]], "cache")
        check_role_digests(published)
        list(pool.map(self.verify_remote, published))
        return published

    def execute(self):
        self.verify_checkout()
        if raw := os.environ.get("RELEASE_PR_PROOF"):
            self.check_pr_proof(json.loads(raw))
        elif not os.environ.get("RELEASE_SELECTION"):
            raise ValueError("Release requires PR proof or a focused selection")
        else:
            plan = json.loads(os.environ["RELEASE_SELECTION"])
            if (
                plan.get("head") != self.sha
                or type(plan.get("broad")) is not bool
                or not FINGERPRINT.fullmatch(plan.get("plan_id", ""))
            ):
                raise ValueError("Selection does not identify the checked release")
            self.result["plan_id"] = plan["plan_id"]
            # The focused runner independently regenerates the complete plan
            # and checks its lane proofs before publication.
            if (
                (self.result["event"] == "push" or plan["broad"])
                and os.environ.get("RELEASE_FULL_RESULT") != "success"
            ):
                raise ValueError("Missing combined Full validation on main")
        if not self.current():
            self.result.update(status="SKIPPED", reason="Main advanced before build")
            return
        if not self.schema_maintenance:
            require_time(self.started, 45, "image verification")
        self.run(
            [
                "docker",
                "login",
                "ghcr.io",
                "-u",
                os.environ["GITHUB_ACTOR"],
                "--password-stdin",
            ],
            name="registry-login",
            stdin=os.environ["GH_TOKEN"],
        )
        inputs = self.inputs()
        with ThreadPoolExecutor(max_workers=5) as pool:
            checks = None
            if "pr_validation" not in self.result:
                checks = pool.submit(self.phase, "checks", self.checks)
            proxy = pool.submit(self.phase, "proxy", self.proxy)
            images = self.phase(
                "build",
                lambda: list(
                    pool.map(lambda role: self.build(role, inputs[role]), ROLES)
                ),
            )
            if checks is not None:
                checks.result()
            proxy.result()
            if not self.current():
                self.result.update(status="SKIPPED", reason="Main advanced before publication")
                return
            if not self.schema_maintenance:
                require_time(self.started, 0, "publication")
            # A lost reply can conceal a committed tag. Do not infer rollback
            # from a failed push, or emit a manifest until every digest verifies.
            self.result["publication"] = "partial_or_unconfirmed"
            images = self.phase("publish", lambda: self.publish_all(pool, images))
            self.result["publication"] = "verified"
        self.result["images"] = images
        if not self.schema_maintenance:
            require_time(self.started, 0, "checked image publication")
        self.result.update(
            preparation_seconds=round(time.time() - self.started, 3),
            status="PASS",
            reason="Published only; no server access"
            if self.publish_only
            else "Images prepared. Deployment variable disabled"
            if os.environ.get("HETZNER_DEPLOY_ENABLED") != "true"
            else "Images prepared",
        )

    def handoff(self, prepared):
        self.verify_checkout()
        if "pr_validation" in prepared:
            self.check_pr_proof(prepared["pr_validation"])
            if "plan_id" in prepared:
                raise ValueError("Ambiguous validation in checked manifest")
        elif FINGERPRINT.fullmatch(prepared.get("plan_id", "")):
            self.result["plan_id"] = prepared["plan_id"]
        else:
            raise ValueError("Missing validation in checked manifest")
        images = prepared.get("images", [])
        if (
            any(
                prepared.get(key) != self.result[key]
                for key in ("sha", "mode", "event", "run_id", "run_attempt")
            )
            or prepared.get("status") != "PASS"
            or prepared.get("publication") != "verified"
            or prepared.get("deployed") is not False
            or type(prepared.get("preparation_seconds")) not in (float, int)
            or not 0 <= prepared["preparation_seconds"] < float("inf")
            or (not self.schema_maintenance and prepared["preparation_seconds"] > PREPARATION_BUDGET_SECONDS)
            or prepared.get("publish_only") is not False
            or prepared.get("schema_maintenance") is not self.schema_maintenance
            or self.publish_only
            or os.environ.get("HETZNER_DEPLOY_ENABLED") != "true"
            or [image["role"] for image in images] != list(ROLES)
        ):
            raise ValueError("Production handoff requires the checked release manifest")
        check_role_digests(images)
        inputs = self.inputs()
        for image in images:
            if (
                not DIGEST.fullmatch(image["digest"])
                or not FINGERPRINT.fullmatch(image["inputs"])
                or inputs[image["role"]] != image["inputs"]
            ):
                raise ValueError(
                    "Checked role digests and inputs do not match the candidate"
                )
        self.result.update(
            images=[
                {key: image[key] for key in ("role", "digest", "inputs")}
                for image in images
            ],
            preparation_seconds=prepared["preparation_seconds"],
        )
        if not self.current():
            self.result.update(
                status="SKIPPED", reason="Main advanced before server handoff"
            )
            return
        host = os.environ.pop("SSH_HOST")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]+", host):
            raise ValueError("Invalid deployment host")
        key, known = self.directory / "key", self.directory / "known_hosts"
        for path, value in (
            (key, os.environ.pop("SSH_KEY")),
            (known, os.environ.pop("SSH_KNOWN_HOSTS")),
        ):
            if not value.strip():
                raise ValueError("Existing restricted SSH configuration is required")
            path.write_text(value + "\n")
            path.chmod(0o600)
        manifest = "".join(i["digest"] + " " + i["inputs"] + "\n" for i in images)
        protocol = (
            "predict-images-v2" if self.schema_maintenance else "predict-images-fast-v2"
        )
        request = (
            protocol
            + "\n"
            + self.sha
            + "\n"
            + os.environ["GITHUB_ACTOR"]
            + "\n"
            + os.environ["GH_TOKEN"]
            + "\n"
            + manifest
        )
        command = [
            "ssh",
            "-i",
            str(key),
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "UserKnownHostsFile=" + str(known),
            "-o",
            "ConnectTimeout=10",
            "predict-deploy@" + host,
        ]
        handler = sha256(
            Path(__file__).with_name("release.sh").read_bytes()
        ).hexdigest()
        binding = " ".join([self.sha, handler, *(image["digest"] for image in images)])

        def deploy():
            response = self.run(
                command,
                name="server-release",
                check=False,
                stdin=request + f"predict-guard-v1 {binding}\n",
            )
            if response.returncode == 0:
                return
            # Only the known v2 refusal after a verified guard-only install
            # can be retried. Never retry an ambiguous or partial deployment.
            log = self.directory / "server-release.log"
            lines = log.read_text(errors="replace").splitlines()
            receipt = f"PREDICT_DATABASE_GUARD_INSTALLED {binding}"
            refusal = "Managed host configuration validation failed; no services or installed configuration changed."
            if (
                response.returncode != 1
                or lines[-2:] != [receipt, refusal]
                or any(line.startswith("PREDICT_") or line in FAST_REFUSALS for line in lines[:-2])
            ):
                self.failed("server-release", response.returncode)
            log.rename(self.directory / "server-guard.log")
            self.result["installed_database_guard"] = handler
            print(
                "Verified database guard installation. Rechecking main before release.",
                flush=True,
            )
            if not self.current():
                self.result.update(
                    status="SKIPPED", reason="Main advanced after guard installation"
                )
                return
            self.run(command, name="server-release", stdin=request)

        self.result["handoff_uncertain"] = True
        self.phase("deploy", deploy)
        if self.result["status"] == "SKIPPED":
            self.result["handoff_uncertain"] = False
            return
        log = (self.directory / "server-release.log").read_text(errors="replace").splitlines()
        receipts = [
            line for line in log
            if line.startswith(("PREDICT_RELEASE_", "PREDICT_DATABASE_GUARD_")) or line in FAST_REFUSALS
        ]
        if receipts == [f"PREDICT_RELEASE_SUPERSEDED {self.sha}"]:
            self.result.update(
                status="SKIPPED",
                handoff_uncertain=False,
                host_unchanged="installed_database_guard" not in self.result,
                reason="Main advanced after server handoff",
            )
            return
        installed = " ".join(
            [
                "PREDICT_RELEASE_DEPLOYED",
                self.sha,
                *(image["digest"] for image in images),
            ]
        )
        if receipts != [installed]:
            raise RuntimeError(
                "Host did not confirm the candidate and exact role digests"
            )
        warnings = {
            MAINTENANCE_WARNINGS.get(line, "other")
            for line in log if line.startswith("Maintenance warning:")
        }
        if "PREDICT_COLLECTOR_DRAIN_STARTED" in log and "PREDICT_COLLECTOR_MAINTENANCE_STARTED" in log:
            self.result["collector_drained_restart"] = True
        self.result.update(
            status="PASS", deployed=True, receipt=installed,
            handoff_uncertain=False, maintenance_warnings=sorted(warnings),
        )

    def report(self, *, handoff=False):
        self.result.update(
            elapsed_seconds=round(time.time() - self.started, 3),
            preparation_budget_seconds=(
                None if self.schema_maintenance else PREPARATION_BUDGET_SECONDS
            ),
            observed_at=datetime.now(timezone.utc).isoformat(),
        )
        # The dedicated handoff upload contains only this allowlisted record.
        # Preserve the historical release/metrics.json path inside its archive.
        root = Path("test-results/handoff" if handoff else "test-results")
        output = root / "release"
        output.mkdir(parents=True, exist_ok=True)
        (output / "metrics.json").write_text(json.dumps(self.result, indent=2) + "\n")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
                summary.write("\n## Personal release " + self.result["status"] + "\n\n")
                summary.write(
                    "Revision `"
                    + self.sha
                    + "`; runner elapsed "
                    + str(self.result["elapsed_seconds"])
                    + " seconds. Queue time is separate.\n\n"
                )
                if "preparation_seconds" in self.result:
                    summary.write(
                        f"Preparation and checks took {self.result['preparation_seconds']} seconds "
                        "before server handoff.\n\n"
                    )
                if self.result.get("handoff_uncertain"):
                    summary.write("Handoff uncertain. Reconcile the host log, lock and running digests before retrying.\n\n")
                elif self.result.get("refusal") == "staging_active":
                    summary.write("Staging owns the host. Main was refused before rollout. Follow the guarded promotion procedure in docs/hetzner.md after the study stops. Rerunning CI cannot switch the host.\n\n")
                elif self.result.get("maintenance_required"):
                    summary.write("Maintenance required. The host refused deployment before rollout because migrations are pending. Obtain separate approval for guarded backup and migration.\n\n")
                elif self.result.get("refusal") == "schema_unverified":
                    summary.write("Schema unverified. The host refused deployment before rollout. Check database access and migration checksums before deciding whether maintenance is needed.\n\n")
                elif self.result.get("collector_drain_unavailable"):
                    summary.write("Collector drain unavailable. Confirm the running version. For a legacy collector, "
                                  "use the one-time permit in docs/hetzner.md under Collector image maintenance "
                                  "before repeating the checked release.\n\n")
                elif self.result.get("refusal") == "collection_continuity":
                    summary.write("Collection continuity unavailable. The host refused deployment before rollout. Reconcile collector identity, configuration and ownership.\n\n")
                elif self.result["status"] == "SKIPPED":
                    summary.write("Superseded. Follow the newest main run.\n\n")
                elif self.result["deployed"]:
                    summary.write("Installed. Verify service health and source progress.\n\n")
                    if self.result.get("collector_drained_restart"):
                        summary.write("Collector drained and restarted. Check source clocks for the coverage gap.\n\n")
                    for warning in self.result["maintenance_warnings"]:
                        summary.write(f"**Maintenance warning** `{warning}`. Check the protected host log.\n\n")
                elif self.result.get("failed_stage") in ("checks", "proxy"):
                    summary.write("Validation failed. Check the focused tests and proxy results. No server handoff.\n\n")
                elif self.result["status"] == "FAIL":
                    summary.write("Release failed before server handoff. Check the candidate, prepared manifest and failed step.\n\n")
                if stage := self.result.get("failed_stage"):
                    summary.write(f"Failed stage `{stage}`.\n\n")
                if self.result.get("alpine_packages") not in (None, "verified"):
                    summary.write(f"Locked Alpine packages failed (`{self.result['alpine_packages']}`). "
                                  "Check the archive cache and signed revisions in docs/CI.md. "
                                  "No images published.\n\n")
                for role, events in self.registry_events.items():
                    for event in events:
                        if event.get("operation") == "docker":
                            summary.write(f"Failed `{role}` `{event['stage']}` (`{event['result']}`). "
                                          "Check the read-only image preview before retrying.\n\n")
                if self.result.get("publication") == "partial_or_unconfirmed":
                    summary.write("Publication incomplete. Inspect per-role registry results. No manifest issued.\n\n")
                summary.write("| Stage | Seconds |\n| --- | ---: |\n")
                for name, value in self.phases.items():
                    summary.write("| " + name + " | " + str(value) + " |\n")
                if self.result.get("reason"):
                    summary.write("\n" + self.result["reason"] + "\n")
        print(json.dumps(self.result, sort_keys=True), flush=True)


def main():
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="predict-release-") as directory:
        release = Release(directory)
        try:
            if sys.argv[1:] == ["--handoff"]:
                release.handoff(json.loads(os.environ["RELEASE_MANIFEST"]))
            elif not sys.argv[1:]:
                release.execute()
                if output := os.environ.get("GITHUB_OUTPUT"):
                    if (
                        release.result.get("images")
                        and release.result["status"] == "PASS"
                    ):
                        with Path(output).open("a") as step:
                            step.write(
                                "manifest="
                                + json.dumps(release.result, separators=(",", ":"))
                                + "\n"
                            )
            else:
                raise ValueError("Expected no arguments or --handoff")
        except Exception as error:
            # Subprocess exceptions and raw server logs may contain secrets.
            # Report bounded categories only and suppress the original traceback.
            release.result.update(
                status="FAIL", reason=release.result.get("refusal", type(error).__name__)
            )
            raise SystemExit("Release failed. See the sanitized release summary.") from None
        finally:
            release.report(handoff=sys.argv[1:] == ["--handoff"])


if __name__ == "__main__":
    main()
