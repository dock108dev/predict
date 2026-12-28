"""Inherited CI boundary for Python tests and their child interpreters.

Enabled only by the offline runner. Historical acquisition inputs and private
owner state are never test inputs; network tests are restricted to loopback.
"""

import ipaddress
import os
import sys


def install(root):
    root = os.path.realpath(root)
    forbidden = tuple(
        os.path.join(root, name) for name in ("evidence", "examples", ".local")
    )
    permitted = [os.path.realpath(sys.prefix)]
    if os.environ.get("PREDICT_CI_REPORT_ROOT"):
        permitted.append(os.path.realpath(os.environ["PREDICT_CI_REPORT_ROOT"]))

    def check(event, args):
        if event in ("open", "os.listdir", "os.scandir") and args:
            name = args[0]
            if isinstance(name, (str, bytes, os.PathLike)):
                path = os.path.realpath(os.fsdecode(name))
                if any(
                    path == prefix or path.startswith(prefix + os.sep)
                    for prefix in forbidden[:2]
                ):
                    raise PermissionError(
                        "CI cannot access historical evidence/examples; use authored test fixtures"
                    )
                private = forbidden[2]
                if (path == private or path.startswith(private + os.sep)) and not any(
                    path == prefix or path.startswith(prefix + os.sep)
                    for prefix in permitted
                ):
                    raise PermissionError("CI cannot access private owner state")
                filename = os.path.basename(path)
                if (
                    os.path.dirname(path) == root
                    and (filename == ".env" or filename.startswith(".env."))
                    and filename not in (".env.example", ".env.sample", ".env.template")
                ):
                    raise PermissionError("CI cannot access private environment files")
        if event == "socket.connect" and len(args) > 1:
            address = args[1]
            if isinstance(address, tuple):
                try:
                    local = (
                        address[0] == "localhost"
                        or ipaddress.ip_address(address[0]).is_loopback
                    )
                except ValueError:
                    local = False
                if not local:
                    raise PermissionError(
                        "Offline CI permits only loopback network connections"
                    )

    if sys.platform.startswith("linux"):
        original_open = os.open

        def open_at(path, flags, mode=0o777, *, dir_fd=None):
            # Audit events omit dir_fd. Keep descriptor-relative lookup intact
            # while giving the guard a resolvable path (including symlinks).
            if dir_fd is not None and not os.path.isabs(path):
                prefix = f"/proc/self/fd/{dir_fd}/"
                if isinstance(path, bytes):
                    path = os.fsencode(prefix) + path
                else:
                    path = prefix + os.fspath(path)
            return original_open(path, flags, mode, dir_fd=dir_fd)

        os.open = open_at
        if original_open in os.supports_dir_fd:
            os.supports_dir_fd.add(open_at)

    sys.addaudithook(check)


if os.environ.get("PREDICT_CI_ISOLATED_ROOT"):
    install(os.environ["PREDICT_CI_ISOLATED_ROOT"])
    # Spawned samplers import Dashboard before the disposable store is bound.
    os.environ["PREDICT_DASHBOARD_ALT_ODDS_LIMIT"] = "500"


# Identify the pytest owner, not the enclosing workflow or dispatcher.
# Each ordinary group writes unique data files into a shared report root.
if (
    os.environ.get("PREDICT_CI_MEASURE_BROWSER") == "true"
    and "PREDICT_CI_COVERAGE" not in os.environ
):
    from pathlib import Path

    report = Path(os.environ["PREDICT_CI_REPORT_ROOT"]).resolve()
    if sys.orig_argv[1:3] == ["-m", "pytest"]:
        if report.name.startswith("group-"):
            os.environ["PREDICT_CI_PROCESS"] = report.name
            report = report.parent
        os.environ["PREDICT_CI_COVERAGE"] = str(report / ".browser")
    elif report.name == "workspace-sql" and os.environ.get("PREDICT_DB_SOCKET"):
        os.environ["PREDICT_CI_COVERAGE"] = str(report / ".browser-sql")


# Opt-in SQL/browser runs already inherit this module across Python processes.
# Each writer has a separate data file, including the replay web and collector.
if destination := os.environ.get("PREDICT_CI_COVERAGE"):
    from pathlib import Path
    from coverage import Coverage

    base = Path(destination).resolve()
    base.mkdir(parents=True, exist_ok=True)
    role = os.environ.pop("PREDICT_CI_PROCESS", "")
    tracker = Coverage(
        config_file=str(Path(__file__).resolve().parents[2] / ".coveragerc"),
        data_file=str(base / ".coverage"),
        data_suffix=True,
        auto_data=True,
        context=f"{base.name}:{role}" if role else base.name,
    )
    tracker.start()
