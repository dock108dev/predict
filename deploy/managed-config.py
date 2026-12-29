"""Validate and atomically install the fixed Predict host configuration bundle."""

import fcntl
from hashlib import sha256
from pathlib import Path
import os
import re
import select
import sqlite3
from contextlib import closing
import stat
import subprocess
import sys
import time
from uuid import UUID


FILES = ("compose.yml", "predict.Caddyfile", "release.sh", "managed-config.py", "image-cleanup.py")
# Only known v2 predecessors can install a new guard through the locked runner.
# Any other host can still use the owner-administered bootstrap.
HOST_ROOT = Path("/srv/predict")
OLD_HANDLER = "1f72059a6c406f52b7550df4817ad208969d9a76795cb8c48a3fae0e2275b6e5"
PRE_CONTINUITY_HANDLER = "831885b6e7481a3965c11dd8db3c3e48bc270bc8b5d4d25d2af0a5ea164df232"
DATABASE_HANDLER = "76ef65fe379c16cce0c1aba5f2ab11710fd3f403bef870cf09d1020289666657"
PRE_DRAIN_HANDLER = "215637b7c02bbf0c0bfe7943395f06148e1144ea63687187fe857c4338336deb"
DATABASE_CHANGE = (
    "postgres:16-bookworm@sha256:a49f7438ba03589f9b1ca062f2da82e899b48ea1dc50d2449fa09a70be83ebca",
    "postgres:16-bookworm@sha256:13549a9e842d6c688c77087e518976f54fa998fb961eeb642e9f86ff0af27caa",
)
MAX_FILE_BYTES = 256 * 1024
PAPER_MOUNT = "/run/predict-novig-paper"
PAPER_KEY_ID = "NOVIG_PAPER_TRADING_KEY_ID"
PAPER_KEY_FILE = "NOVIG_PAPER_TRADING_KEY_FILE"
OWNER_PROXY = "/run/predict-owner-proxy"
OWNER_AUTH = "/run/predict-owner-auth"
OWNER_ADMIN = "/run/predict-caddy-admin"
OWNER_COMMAND = [
    "python", "-m", "app.dashboard.web_runtime", "--owner-socket",
    OWNER_PROXY + "/web.sock", "--port", "8784",
]


def owner_proxy_permissions(release_root):
    from pwd import getpwnam

    caddy = getpwnam("caddy")
    auth = Path(release_root) / "owner-auth"
    for name, mode, uid, gid, check in (
        (Path(OWNER_PROXY), 0o2750, 10001, caddy.pw_gid, stat.S_ISDIR),
        (Path(OWNER_ADMIN), 0o700, caddy.pw_uid, caddy.pw_gid, stat.S_ISDIR),
        (Path(OWNER_ADMIN) / "admin.sock", None, caddy.pw_uid, caddy.pw_gid, stat.S_ISSOCK),
        (auth, 0o700, 10001, 10001, stat.S_ISDIR),
        (auth / "predict-auth", 0o400, 10001, 10001, stat.S_ISREG),
    ):
        info = name.lstat()
        if not (check(info.st_mode) and info.st_uid == uid and info.st_gid == gid
                and (mode is None or stat.S_IMODE(info.st_mode) == mode)):
            raise ValueError("Prepare the permissioned owner proxy and Caddy admin paths before rollout")


def owner_proxy_probe():
    result = subprocess.run(
        ["runuser", "--user", "caddy", "--", "curl", "--silent", "--show-error", "--max-time", "4",
         "--unix-socket", OWNER_PROXY + "/web.sock", "--header", "Host: 127.0.0.1:8784",
         "--output", "/dev/null", "--write-out", "%{http_code}", "http://localhost/api/health"],
        check=True, stdout=subprocess.PIPE, text=True,
    )
    if result.stdout != "401":
        raise ValueError("Permissioned owner proxy did not challenge an unsigned health request")


def bundle(directory):
    directory = Path(directory)
    for name in FILES:
        path = directory / name
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE_BYTES:
            raise ValueError("Invalid managed configuration file: " + name)


def mount(service, target):
    matches = [item for item in service.get("volumes", []) if item.get("target") == target]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous persistent mount: " + target)
    item = matches[0]
    return item.get("type"), item.get("source"), bool(item.get("read_only"))


def database_profile(compose, root):
    applications = ("web", "collector", "archive")
    services = compose["services"]
    environments = [services[role].get("environment", {}) for role in applications]
    roles = tuple(env.get("PREDICT_DB_ROLE", "prediction_arb") for env in environments)
    expected = tuple("predict_" + role for role in applications)
    if roles not in (("prediction_arb",) * 3, expected):
        raise ValueError("Configure all three dedicated PostgreSQL roles together")
    split = roles == expected
    for role, env in zip(applications, environments, strict=True):
        target = "/run/predict-db-password"
        if env.get("PREDICT_DB_PASSWORD") or env.get("PREDICT_DB_PASSWORD_FILE") not in (None, target):
            raise ValueError("Compose runtime credentials must use their private file")
        if not split and target not in {vol.get("target") for vol in services[role].get("volumes", [])}:
            # Accept the previous legacy layout during a managed update.
            continue
        source = str(Path(root).resolve() / ("postgres-" + role)) if split else "/dev/null"
        if mount(services[role], target) != ("bind", source, True):
            raise ValueError("Unexpected PostgreSQL credential mount for " + role)
        if split:
            info = Path(source).lstat()
            if not (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o400 and info.st_uid == 10001):
                raise ValueError("Expected a private PostgreSQL credential file for " + role)
    return "split" if split else "legacy"


def validate_paper_credentials(services, root):
    source = Path(root) / "novig-paper"
    for role, service in services.items():
        environment = service.get("environment", {})
        volumes = service.get("volumes", [])
        targets = {item.get("target") for item in volumes}
        if role != "web":
            if (environment.keys() & {PAPER_KEY_ID, PAPER_KEY_FILE} or PAPER_MOUNT in targets
                    or any(item.get("source") == str(source) for item in volumes)):
                raise ValueError("Novig Paper credentials are private to Predict web")
            continue
        if PAPER_MOUNT in targets and mount(service, PAPER_MOUNT) != ("bind", str(source), True):
            raise ValueError("Novig Paper needs the dedicated read-only web mount")
        key_id, key_file = environment.get(PAPER_KEY_ID), environment.get(PAPER_KEY_FILE)
        if not key_id and not key_file:
            continue
        if not key_id or key_file != PAPER_MOUNT + "/trading.pem" or PAPER_MOUNT not in targets:
            raise ValueError("Novig Paper needs both scoped credential settings and the web mount")
        try:
            UUID(key_id)
            directory = source.lstat()
            key = (source / "trading.pem").lstat()
            config = (Path(root) / "novig-paper.env").lstat()
        except (OSError, ValueError):
            raise ValueError("Novig Paper credential files or identifier are invalid") from None
        if not (stat.S_ISDIR(directory.st_mode) and stat.S_IMODE(directory.st_mode) == 0o500
                and directory.st_uid == 10001 and stat.S_ISREG(key.st_mode)
                and stat.S_IMODE(key.st_mode) == 0o400 and key.st_uid == 10001
                and stat.S_ISREG(config.st_mode) and stat.S_IMODE(config.st_mode) == 0o600
                and config.st_uid == 0):
            raise ValueError("Novig Paper credential files must use the private web permissions")


class DatabaseGuardRequired(ValueError):
    def __init__(self, images):
        super().__init__("Install the checked database transition guard with bootstrap-release.sh first")
        self.images = images


def validate_compose(candidate, previous, root, *, database_transition=False):
    """A release may change code/configuration, never select a new owner store."""
    root = str(Path(root).resolve())
    services = candidate.get("services", {})
    old = previous.get("services", {})
    if candidate.get("name") != "predict" or set(services) != {"db", "web", "collector", "archive"}:
        raise ValueError("The host must remain the dedicated Predict Compose project")
    db_images = (old.get("db", {}).get("image", ""), services["db"].get("image", ""))
    if not all(re.fullmatch(r"postgres:16-bookworm@sha256:[0-9a-f]{64}", image)
               for image in db_images):
        raise ValueError("Expected pinned PostgreSQL 16 Bookworm images")
    database_profile(candidate, root)
    validate_paper_credentials(services, root)
    if services["db"].get("network_mode") != "none":
        raise ValueError("PostgreSQL must remain network isolated")
    if services["db"].get("ports"):
        raise ValueError("PostgreSQL must not expose a host port")
    if services["archive"].get("network_mode") != "none":
        raise ValueError("The archive must remain network isolated")
    web = services["web"]
    if web.get("ports") or web.get("network_mode") == "host" or web.get("command") != OWNER_COMMAND:
        raise ValueError("Predict web must use its permissioned proxy socket")
    if mount(web, OWNER_PROXY) != ("bind", OWNER_PROXY, False):
        raise ValueError("Predict web requires the dedicated proxy socket directory")
    if mount(web, OWNER_AUTH) != ("bind", root + "/owner-auth", True):
        raise ValueError("Predict web requires the dedicated read-only owner credential directory")
    owner_proxy_permissions(root)
    for role in ("db", "collector", "archive"):
        if any(vol.get("source") in (OWNER_PROXY, root + "/owner-auth")
               for vol in services[role].get("volumes", [])):
            raise ValueError("Owner proxy files are private to web")
    protected = {
        "db": ("/var/lib/postgresql/data", "/run/predict-postgres"),
        "web": ("/run/predict-postgres",),
        "collector": ("/predict/.local", "/run/predict-postgres", "/run/predict-secrets"),
        "archive": ("/run/predict-postgres", "/archive"),
    }
    for role, targets in protected.items():
        if role not in old:
            raise ValueError("The current protected service is missing: " + role)
        for target in targets:
            if mount(services[role], target) != mount(old[role], target):
                raise ValueError("A release cannot relocate protected state: " + role + target)
    volume = mount(services["db"], "/var/lib/postgresql/data")
    if volume != ("volume", "postgres", False) or (
        candidate.get("volumes", {}).get("postgres", {}).get("name") != "predict_postgres"
        or candidate["volumes"]["postgres"] != previous.get("volumes", {}).get("postgres")
    ):
        raise ValueError("The existing PostgreSQL volume must remain unchanged")
    state = "/predict/.local"
    old_web_state = mount(old["web"], state)
    if old_web_state[:2] != ("bind", root + "/state"):
        raise ValueError("The existing private owner state must remain mounted")
    if mount(services["web"], state) != ("bind", root + "/state", True):
        raise ValueError("Predict web must have read-only access to the existing private owner state")
    prepared = "/predict/prepared"
    if candidate.get("volumes", {}).get("prepared") != {"name": "predict_prepared"}:
        raise ValueError("Prepared views require the dedicated Predict volume")
    if mount(services["web"], prepared) != ("volume", "prepared", False):
        raise ValueError("Predict web must use the dedicated prepared views mount")
    if services["web"].get("environment", {}).get("PREDICT_PREPARED_VIEWS") != prepared:
        raise ValueError("Predict web must publish prepared views to the dedicated mount")
    allowed_web_mounts = {state, prepared, "/run/predict-postgres", "/run/predict-db-password",
                          PAPER_MOUNT, OWNER_PROXY, OWNER_AUTH}
    if any(item.get("target") not in allowed_web_mounts for item in services["web"].get("volumes", [])):
        raise ValueError("Predict web cannot add an unrecognized mount")
    if mount(services["collector"], state) != ("bind", root + "/state", False):
        raise ValueError("The collector must retain write access to the existing private owner state")
    sql_caps = {
        str(services[role].get("environment", {}).get("PREDICT_DATABASE_CAP_GIB"))
        for role in ("web", "collector")
    }
    if len(sql_caps) != 1 or not sql_caps <= {"4", "4.5", "4.75", "16"}:
        raise ValueError("Web and collector must use the same supported SQL storage guard")
    if mount(services["collector"], "/run/predict-secrets") != ("bind", root + "/provider-secrets", True):
        raise ValueError("Provider credentials must remain read-only and collector-only")
    for role in ("web", "archive"):
        if any(item.get("target") == "/run/predict-secrets" for item in services[role].get("volumes", [])):
            raise ValueError("Provider credentials cannot be mounted into " + role)
    for role in ("db", "collector", "archive"):
        if any(item.get("source") == "prepared" for item in services[role].get("volumes", [])):
            raise ValueError("Prepared views are private to the web role")
    if db_images[0] != db_images[1] and not database_transition:
        raise DatabaseGuardRequired(db_images)
    return db_images


def stage_caddy(main, site, destination):
    source = Path(main).read_text()
    pattern = r"(?m)^([ \t]*)import[ \t]+/etc/caddy/predict\.Caddyfile[ \t]*(?:#[^\n]*)?$"
    source, count = re.subn(pattern, lambda match: match[1] + 'import "' + str(Path(site).resolve()) + '"', source)
    if count != 1:
        raise ValueError("Caddy must import the managed Predict site exactly once")
    Path(destination).write_text(source)


def sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write(path, body, mode, owner=None):
    path = Path(path)
    temporary = path.with_name(path.name + ".release-" + str(os.getpid()))
    try:
        with temporary.open("xb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        if owner is not None:
            os.chown(temporary, *owner)
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def install_database_guard(root, images, services, request, *, prior=OLD_HANDLER):
    """The old v2 handler must exit before changing any service or Compose file."""
    directory = Path(__file__).parent
    root = Path(root)
    if ((prior == OLD_HANDLER and images != DATABASE_CHANGE) or root != HOST_ROOT or Path.cwd() != root or
            directory.parent != root or not directory.name.startswith(".release.")):
        raise ValueError("Unexpected guard transition or staging directory")
    roles = [services[role]["image"] for role in ("web", "collector", "archive")]
    if not all(re.fullmatch(r"ghcr\.io/dock108dev/predict@sha256:[0-9a-f]{64}", ref) for ref in roles):
        raise ValueError("Unexpected guard role image")
    match = re.fullmatch(r"predict-guard-v1 ([0-9a-f]{40}) " + DATABASE_HANDLER + " " +
                         re.escape(" ".join(roles)) + "\n", request)
    if not match:
        raise ValueError("Expected explicit checked guard request")
    installed = root / "release.sh"
    lock = root / "deploy.lock"
    for path, kind in ((root, stat.S_ISDIR), (directory, stat.S_ISDIR),
                       (installed, stat.S_ISREG), (lock, stat.S_ISREG)):
        info = path.lstat()
        if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("Expected protected deployment paths")
    # The forced command holds an exclusive flock on inherited descriptor 9.
    # A separate open must conflict and the inherited description must own it.
    if not os.path.samestat(lock.lstat(), os.fstat(9)):
        raise ValueError("Missing deployment lock")
    with lock.open("rb") as probe:
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            raise ValueError("Deployment lock is not held")
    bundle(directory)
    checked = (directory / "release.sh").read_bytes()
    if sha256(installed.read_bytes()).hexdigest() != prior or sha256(checked).hexdigest() != DATABASE_HANDLER:
        raise ValueError("Unexpected release handler, use bootstrap-release.sh")
    atomic_write(installed, checked, 0o755)
    if installed.read_bytes() != checked:
        raise ValueError("Could not confirm installed release guard")
    print("PREDICT_DATABASE_GUARD_INSTALLED", match[1], DATABASE_HANDLER, *roles, file=sys.stderr, flush=True)


def install(directory, root, caddy_directory):
    """Restore all prior files if validation/reload refuses the candidate."""
    directory, root, caddy_directory = map(Path, (directory, root, caddy_directory))
    bundle(directory)
    targets = ((root / "compose.yml", "compose.yml", 0o644),
               (caddy_directory / "predict.Caddyfile", "predict.Caddyfile", 0o644),
               (root / "release.sh", "release.sh", 0o755))
    originals = []
    for path, _, _ in targets:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Managed host destinations must be existing regular files")
        originals.append((path, path.read_bytes(), stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid)))
    try:
        owner_proxy_probe()
        for (path, name, mode), (_, _, _, owner) in zip(targets[:2], originals[:2], strict=True):
            atomic_write(path, (directory / name).read_bytes(), mode, owner)
        subprocess.run(["caddy", "validate", "--config", str(caddy_directory / "Caddyfile"),
                        "--adapter", "caddyfile"], check=True)
        subprocess.run(["systemctl", "reload", "caddy"], check=True)
        path, name, mode = targets[2]
        atomic_write(path, (directory / name).read_bytes(), mode, originals[2][3])
    except BaseException:
        for path, body, mode, owner in originals:
            atomic_write(path, body, mode, owner)
        subprocess.run(["systemctl", "reload", "caddy"], check=False)
        raise


def collector_window(action, sha, incumbent):
    """Host-only maintenance decision, checked under the deployment lock."""
    path = Path("collector-replacement.once")
    info = path.lstat()
    expected = f"{sha}\n{incumbent}\n".encode()
    if not (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.geteuid() and info.st_nlink == 1
            and 0 <= time.time() - info.st_mtime <= 900
            and info.st_size == len(expected) and path.read_bytes() == expected):
        raise ValueError("Collector replacement requires a current owner maintenance decision")
    if action == "consume-collector-window":
        owner_proxy_probe()
        ledger = Path("state/predict-odds/sportsgameodds-ledger.sqlite3")
        with closing(sqlite3.connect(ledger.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("SELECT 1 FROM sgo_object_reservation WHERE status IN ('held','overrun') LIMIT 1").fetchone():
                raise ValueError("Wait for provider work to settle before replacement")
        path.unlink()
        sync_directory(path.parent)


def main():
    import json

    action, *args = sys.argv[1:]
    if action == "validate-compose":
        candidate, previous, root, *options = args
        if options not in ([], ["--database-transition"], ["--database-transition", "--continuity"],
                           ["--database-transition", "--collector-drain"]):
            raise ValueError("Unexpected database transition options")
        config = json.loads(Path(candidate).read_text())
        installed = json.loads(Path(previous).read_text())
        # v2 consumes exactly three role lines. Only the checked runner adds
        # the optional trailing guard request. Never wait on an idle caller.
        request = os.read(0, 1024).decode() if select.select([0], [], [], 0)[0] else ""
        try:
            images = validate_compose(config, installed,
                                      root, database_transition=bool(options))
        except DatabaseGuardRequired as error:
            if not request:
                raise
            install_database_guard(root, error.images, config["services"], request)
            raise SystemExit(1)  # The old process cannot drive this transition.
        if options == ["--database-transition", "--continuity"]:
            install_database_guard(root, images, config["services"], request, prior=PRE_DRAIN_HANDLER)
            raise SystemExit(1)
        if options == ["--database-transition"]:
            # The previous handler redirects stdout to its private pin file.
            # Only its verified guard receipt on stderr can authorize a retry.
            install_database_guard(root, images, config["services"], request, prior=PRE_CONTINUITY_HANDLER)
            raise SystemExit(1)
        if not options:
            raise ValueError("Install the checked release guard with bootstrap-release.sh first")
        for manifest in (config, installed):
            manifest["services"].pop("web")
        print(*images, "web" if config == installed else "shared")
    elif action in ("check-collector-window", "consume-collector-window"):
        collector_window(action, *args)
    elif action == "verify-drain":
        owner_proxy_probe()
        ledger = Path("state/predict-odds/sportsgameodds-ledger.sqlite3")
        with closing(sqlite3.connect(ledger.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("""SELECT 1 FROM sgo_object_reservation
                    WHERE status IS NULL OR status NOT IN ('resolved','interrupted')
                    UNION ALL SELECT 1 FROM sgo_working_publication LIMIT 1""").fetchone():
                raise ValueError("Unsettled provider work blocks automatic replacement")
    elif action == "database-profile":
        print(database_profile(json.loads(Path(args[0]).read_text()), args[1]))
    elif action == "stage-caddy":
        stage_caddy(*args)
    elif action == "install":
        install(*args)
    elif action == "bundle":
        bundle(*args)
    else:
        raise ValueError("Unknown managed configuration action")


if __name__ == "__main__":
    main()
