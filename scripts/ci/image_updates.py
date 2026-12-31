"""Compare vendor tags with pinned inputs without pulling or running new images."""

import os
from pathlib import Path
import re
import subprocess

import image_advisories as scan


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
                scan.DIGEST_FORMAT,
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
                f"::warning::{owner} engineering should qualify the new {tag} digest and rescan."
            )
            lines.append(
                f"- {owner} engineering should qualify `{tag}@{latest}` and rescan."
            )
    lines.extend(
        [
            "",
            "A changed digest does not prove remediation. It needs [image qualification](https://github.com/dock108dev/predict/blob/main/docs/CI.md#image-qualification) before release.",
        ]
    )
    return "\n".join(lines) + "\n", failed


if __name__ == "__main__":
    images = scan.external_images(
        Path("Dockerfile").read_text(), Path("deploy/compose.yml").read_text()
    )
    summary, failed = check(images, scan.run)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as file:
            file.write(summary)
    else:
        print(summary)
    raise SystemExit(int(failed))
