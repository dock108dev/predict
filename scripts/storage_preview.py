"""Private local storage inventory. Prints JSON and has no deletion mode."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess


ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = (".local", ".venv", ".env", ".pytest_cache", ".ruff_cache", "test-results", "build")
DIRECTORY = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
CACHE_FILE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+/[0-9]+")
TAG = b"Signature: 8a477f597d28d172789f06886806bc55"


def policy(name):
    """Names can make protection stricter. Only the isolated lint cache is eligible."""
    if name == ".ruff_cache":
        return "Ruff", "lint cache", "regenerate with Ruff", "disposable"
    if name in (".venv", ".pytest_cache", "test-results", "build"):
        return "development", "environment, build or test output", "may contain unique evidence", "review"
    if name == ".local/dev-snapshot":
        return "dev-snapshot", "dumps and local clusters", "requires matching verified dump", "recovery"
    if name.startswith((".local/postgres", ".local/pgsocket")):
        return "project-postgres", "working database", "live state", "live"
    if name.startswith((".local/personal-server-", ".local/predict-r2-", ".local/host-backup-",
                        ".local/live-t10-worker-roles-", ".local/predict-runway-")):
        return "operations", "release and recovery evidence", "retain checkpoint", "recovery"
    if re.search("backup|recovery|migration|snapshot|reset|dump|cutover", name, re.I):
        return "operations", "possible recovery material", "retain checkpoint", "recovery"
    if name == ".env" or re.search("ledger|credential|quota|account|config|journal|secret", name, re.I):
        return "owner", "configuration or protected records", "do not regenerate", "protected"
    return "unconfirmed", "working state or evidence", "unknown", "protected"


def open_paths(root):
    """Point-in-time hint only. Missing process visibility disables proposals."""
    try:
        result = subprocess.run(["lsof", "-n", "-P", "-w", "-Fn", "-u", str(os.getuid())],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    prefix = b"n" + os.fsencode(root) + b"/"
    return {os.fsdecode(line[len(prefix):]) for line in result.stdout.splitlines() if line.startswith(prefix)}


@contextmanager
def directory(parent, name, expected):
    child = os.open(name, DIRECTORY, dir_fd=parent)
    try:
        if not os.path.samestat(expected, os.fstat(child)):
            raise OSError("Directory changed during scan")
        yield child
    finally:
        os.close(child)


def key(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_blocks, info.st_mtime_ns,
            info.st_ctime_ns, info.st_mode, info.st_nlink, info.st_uid)


def scan(parent, name, device, relative, row, seen, digest, cache):
    try:
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        digest.update(repr((relative, key(before))).encode("utf-8", "surrogateescape"))
        identity = (before.st_dev, before.st_ino)
        if before.st_dev != device:
            row["warnings"].add("other filesystem")
            return
        row["entries"] += 1
        row["modified_ns"] = max(row["modified_ns"], before.st_mtime_ns)
        row["apparent"] += before.st_size
        if identity not in seen:
            row["allocated"] += before.st_blocks * 512
            seen.add(identity)
        else:
            row["warnings"].add("shared inode")
        if stat.S_ISLNK(before.st_mode):
            row["warnings"].add("link excluded")
            return
        if before.st_uid != os.getuid():
            row["warnings"].add("different owner")
        if stat.S_ISDIR(before.st_mode):
            if cache and relative and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", relative):
                row["warnings"].add("unknown cache directory")
            with directory(parent, name, before) as child:
                for filename in sorted(os.listdir(child)):
                    path = f"{relative}/{filename}" if relative else filename
                    scan(child, filename, device, path, row, seen, digest, cache)
        elif not stat.S_ISREG(before.st_mode):
            row["warnings"].add("special file")
        elif before.st_nlink != 1:
            row["warnings"].add("hard link")
        elif cache:
            if CACHE_FILE.fullmatch(relative):
                row["cache_bytes"] += before.st_blocks * 512
            elif relative == "CACHEDIR.TAG":
                fd = os.open(name, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY, dir_fd=parent)
                with os.fdopen(fd, "rb") as tag:
                    row["cache_tag"] = key(os.fstat(fd)) == key(before) and tag.read(len(TAG) + 1) == TAG
            elif relative != ".gitignore":
                row["warnings"].add("unknown cache file")
        if key(os.stat(name, dir_fd=parent, follow_symlinks=False)) != key(before):
            row["warnings"].add("changed during scan")
    except OSError:
        row["warnings"].add("unreadable or replaced")


def measure(parent, name, path, seen):
    owner, purpose, reproduction, retention = policy(path)
    row = dict(path=path, owner=owner, purpose=purpose, reproducibility=reproduction, retention=retention,
               backup="unverified", entries=0, modified_ns=0, apparent=0, allocated=0, warnings=set(),
               cache_bytes=0, cache_tag=False)
    digest = hashlib.sha256()
    scan(parent, name, os.fstat(parent).st_dev, "", row, seen, digest, path == ".ruff_cache")
    row["metadata_sha256"] = digest.hexdigest()
    row["modified_utc"] = datetime.fromtimestamp(row.pop("modified_ns") / 1e9, timezone.utc).isoformat()
    return row


def inventory(root):
    rows = []
    seen = set()
    fd = os.open(root, DIRECTORY)
    try:
        names = os.listdir(fd)
        for name in ARTIFACTS:
            if name not in names:
                continue
            if name == ".local":
                # Reject redirected roots. Never emit partial JSON on interruption.
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if info.st_dev != os.fstat(fd).st_dev:
                    raise ValueError("Private storage is on another filesystem")
                with directory(fd, name, info) as local:
                    for child in sorted(os.listdir(local)):
                        rows.append(measure(local, child, ".local/" + child, seen))
            else:
                rows.append(measure(fd, name, name, seen))
        opened = open_paths(root)
        for row in rows:
            path = row["path"]
            if opened is None:
                row["warnings"].add("open files unknown")
            elif any(file == path or file.startswith(path + "/") for file in opened):
                row["warnings"].add("open file")
            row["preview"] = "retain"
            row["candidate_upper_bytes"] = 0
            if path == ".ruff_cache":
                if not row["cache_tag"]:
                    row["warnings"].add("missing cache marker")
                repeated = measure(fd, path, path, set())
                if repeated["warnings"] or repeated["metadata_sha256"] != row["metadata_sha256"]:
                    row["warnings"].add("unstable cache")
                if row["cache_bytes"] and not row["warnings"]:
                    row["preview"] = "review numeric Ruff cache entries only"
                    row["candidate_upper_bytes"] = row["cache_bytes"]
            row["warnings"] = sorted(row["warnings"])
        fs = os.fstatvfs(fd)
        return dict(available_bytes=fs.f_bavail * fs.f_frsize, guaranteed_reclaimable=0,
                    candidate_upper_bytes=sum(r["candidate_upper_bytes"] for r in rows), reclaimed=0,
                    inventory=sorted(rows, key=lambda r: (-r["allocated"], r["path"])))
    finally:
        os.close(fd)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(inventory(ROOT), indent=2))


if __name__ == "__main__":
    main()
