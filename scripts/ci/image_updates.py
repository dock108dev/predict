"""Compare vendor tags with pinned inputs without pulling or running new images."""

import os
from pathlib import Path
import re
import subprocess

import image_advisories as scan


def check(images, inspect):
    lines = ["## Vendor image updates", ""]
    failed = False
    for name, issue in (("postgres", 234), ("base-dependencies", 235)):
        tag, pinned = images[name].split("@")
        try:
            latest = inspect(
                "docker",
                "buildx",
                "imagetools",
                "inspect",
                tag,
                "--format",
                "{{.Manifest.Digest}}",
            )
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", latest):
                raise ValueError("Invalid digest")
        except (OSError, subprocess.SubprocessError, ValueError):
            failed = True
            print(f"::error::Could not verify the current {tag} digest")
            lines.append(f"- Lookup failed for `{tag}` (#{issue}).")
            continue
        if latest == pinned:
            lines.append(f"- `{tag}` matches the pin (#{issue}).")
        else:
            print(f"::warning::Review the new {tag} digest for #{issue}")
            lines.append(f"- Review `{tag}@{latest}` for #{issue}.")
    lines.extend(
        [
            "",
            "A changed digest needs [image qualification](https://github.com/dock108dev/predict/blob/main/docs/CI.md#image-qualification) before release.",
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
