"""Retrieve one trusted daily checkpoint and its verified dependencies off-host."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from deploy.offsite import checkpoint, database
from deploy.offsite.r2_storage import R2Storage
from scripts.decrypt_predict_backup import decrypt_backup


def restore_bundle(storage, day, certificate, private_key, output):
    """Publish only after the full envelope and every external receipt match."""
    if output.exists() or output.is_symlink():
        raise FileExistsError("Use a new destination")
    key = database.object_key(f"daily-{day}.joint.dump.cms")
    receipt = io.BytesIO()
    storage._download(database.checksum_key(key), output=receipt, limit=4096)
    expected = json.loads(receipt.getvalue())
    if expected["key"] != key:
        raise ValueError("Wrong daily checksum")
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        target = Path(folder) / "restored"
        target.mkdir(mode=0o700)
        sealed = Path(folder) / "daily.cms"
        if storage.get_verified(key, sealed, expected["sha256"]) != expected:
            raise ValueError("Mismatched daily receipt")
        decrypted = Path(folder) / "bundle.zip"
        decrypt_backup(sealed, decrypted, certificate, private_key)
        with zipfile.ZipFile(decrypted) as archive:
            manifest = json.loads(archive.read("checkpoint.json"))
            cutoff = datetime.fromisoformat(manifest["cutoff"])
            members = manifest["members"]
            if (manifest["version"] != 1 or cutoff.utcoffset() is None
                    or cutoff.astimezone(timezone.utc).date() != day
                    or set(manifest["fingerprints"]) != set(checkpoint.TABLES)
                    or manifest["collection_enabled"] != ("collection-enabled" in members)
                    or not (checkpoint.REQUIRED | {"database.dump"}).issubset(members)
                    or sorted(archive.namelist()) != sorted([*members, "checkpoint.json"])):
                raise ValueError("Incomplete or mismatched daily checkpoint")
            for name, (size, digest) in members.items():
                relative = Path(name)
                if (relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name
                        or "\\" in name or archive.getinfo(name).file_size != size):
                    raise ValueError("Invalid checkpoint member")
                path = target / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, path.open("xb+") as destination:
                    shutil.copyfileobj(source, destination, length=1024**2)
                    destination.seek(0)
                    if hashlib.file_digest(destination, "sha256").hexdigest() != digest:
                        raise ValueError("Checkpoint member mismatch")
        checkpoint.check_originals(
            {name: (target / name).read_bytes() for name in checkpoint.REQUIRED}, members,
        )

        def recover_reference(item):
            ref, (size, digest) = item
            if re.fullmatch(r"market-evidence/v1/[0-9a-f]{64}\.zip", ref) and Path(ref).stem == digest:
                path = target / checkpoint.MARKETS / Path(ref).name
            elif re.fullmatch(r"routine/v1/[a-z_]+/\d{4}-\d{2}-\d{2}/[0-9a-f]{64}\.jsonl\.zst", ref):
                path = target / "odds-archive" / ref.removeprefix("routine/")
                if date.fromisoformat(path.parent.name) >= day:
                    raise ValueError("Reference outside closed archive")
            else:
                raise ValueError("Unexpected offsite reference")
            path.parent.mkdir(parents=True, exist_ok=True)
            actual = storage.get_verified(ref, path, digest)
            if actual != dict(key=ref, sha256=digest, bytes=size):
                raise ValueError("Offsite reference mismatch")

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(recover_reference, manifest["remote"].items(), buffersize=8))
        (target / "checkpoint.json").write_text(json.dumps(manifest, indent=2))
        target.rename(output)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    for field in ("settings", "certificate", "key", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    manifest = restore_bundle(R2Storage(args.settings), args.day, args.certificate, args.key, args.output)
    print(json.dumps(dict(cutoff=manifest["cutoff"], members=len(manifest["members"]),
                          references=len(manifest["remote"]), dump=manifest["members"]["database.dump"])))


if __name__ == "__main__":
    main()
