"""Compare vendor tags with pinned inputs without pulling or running new images."""

import os
from pathlib import Path
import re
import subprocess

PIN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]+@sha256:[a-f0-9]{64}")
ROLES = ("web", "collector", "archive")
# Buildx 0.31 prints the entire manifest for the bare .Manifest.Digest template.
DIGEST_FORMAT = '{{printf "%s" .Manifest.Digest}}'


def external_images(dockerfile, compose):
    stages = {}
    for line in dockerfile.splitlines():
        if not re.match(r"^\s*FROM\b", line, re.IGNORECASE):
            continue
        match = re.fullmatch(
            r"\s*FROM\s+(?:--platform=linux/amd64\s+)?(\S+)\s+AS\s+([\w-]+)\s*",
            line,
            re.IGNORECASE,
        )
        if not match or match[2] in stages:
            raise ValueError("Unsupported or duplicate Dockerfile stage")
        stages[match[2]] = match[1]
    if (
        set(stages) != {"uv", "base", "dependencies", "runtime", *ROLES}
        or stages["runtime"] != "base"
        or stages["dependencies"] != "base"
        or any(stages[role] != "runtime" for role in ROLES)
    ):
        raise ValueError("Review changed build stages")
    (db,) = re.findall(r"^\s+image:\s+(postgres:\S+)$", compose, re.MULTILINE)
    bases = {
        "base-uv": stages["uv"],
        "base-dependencies": stages["base"],
        "postgres": db,
    }
    if not all(PIN.fullmatch(ref) for ref in bases.values()):
        raise ValueError("Dockerfile external stages and PostgreSQL must all be pinned")
    return bases


def run(*args):
    return subprocess.run(
        args, capture_output=True, check=True, text=True, timeout=60
    ).stdout.strip()


def check(images, inspect):
    lines = ["## Vendor image updates", ""]
    failed = False
    for name, owner in (("postgres", "Database"), ("base-dependencies", "Application")):
        tag, pinned = images[name].split("@")
        try:
            latest = inspect(
                "docker",
                "buildx",
                "imagetools",
                "inspect",
                tag,
                "--format",
                DIGEST_FORMAT,
            )
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", latest):
                raise ValueError("Invalid digest")
        except (OSError, subprocess.SubprocessError, ValueError):
            failed = True
            print(f"::error::Could not verify the current {tag} digest")
            lines.append(f"- Lookup failed for `{tag}`.")
            continue
        if latest == pinned:
            lines.append(f"- `{tag}` matches the pin.")
        else:
            print(
                f"::warning::{owner} engineering should qualify the new {tag} digest."
            )
            lines.append(f"- {owner} engineering should qualify `{tag}@{latest}`.")
    lines.extend(
        [
            "",
            "A changed digest does not prove remediation. It needs [image qualification](https://github.com/dock108dev/predict/blob/main/docs/CI.md#image-qualification) before release.",
        ]
    )
    return "\n".join(lines) + "\n", failed


if __name__ == "__main__":
    images = external_images(
        Path("Dockerfile").read_text(), Path("deploy/compose.yml").read_text()
    )
    summary, failed = check(images, run)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as file:
            file.write(summary)
    else:
        print(summary)
    raise SystemExit(int(failed))
