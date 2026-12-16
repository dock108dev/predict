"""Scan only exported publishable files; keep secrets fully redacted and local."""

import json
import hashlib
import argparse
import gzip
from io import BytesIO
import re
from datetime import date
from pathlib import Path
import subprocess
import tempfile
import zipfile
from export import export


ARCHIVE_DEPTH = 3
ARCHIVE_MEMBERS = 4096
ARCHIVE_MEMBER_BYTES = 8 * 1024 * 1024
ARCHIVE_TOTAL_BYTES = 128 * 1024 * 1024
ARCHIVE_INPUT_BYTES = 16 * 1024 * 1024
ARCHIVE_SUFFIXES = (".zip", ".gz", ".tar", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".zst")
MEMBER_PATH = re.compile(r"[A-Za-z0-9_. ()@+/-]{1,512}")


def safe_member(value):
    if (
        not MEMBER_PATH.fullmatch(value)
        or value.startswith("/")
        or ".." in value.split("/")
    ):
        raise ValueError("Unsafe scanner member path")
    return value


def validate_expansion(source):
    """Check expanded bytes and nesting before giving archives to Gitleaks."""
    remaining_bytes, remaining_members = ARCHIVE_TOTAL_BYTES, ARCHIVE_MEMBERS

    def member(stream):
        nonlocal remaining_bytes, remaining_members
        limit = min(ARCHIVE_MEMBER_BYTES, remaining_bytes)
        body = stream.read(limit + 1)
        if not remaining_members or len(body) > limit:
            raise ValueError("Scanner archive expansion budget exceeded")
        remaining_members -= 1
        remaining_bytes -= len(body)
        return body

    def visit(name, stream, depth):
        nonlocal remaining_members
        signature = stream.read(6)
        stream.seek(0)
        is_zip = signature.startswith(b"PK\x03\x04") or signature.startswith(
            b"PK\x05\x06"
        )
        is_gzip = signature.startswith(b"\x1f\x8b")
        if not is_zip and not is_gzip and not name.lower().endswith(ARCHIVE_SUFFIXES):
            return
        if depth > ARCHIVE_DEPTH:
            raise ValueError("Scanner archive depth exceeded")
        if is_zip:
            with zipfile.ZipFile(stream) as archive:
                names = set()
                if len(archive.infolist()) > remaining_members:
                    raise ValueError("Scanner archive member limit exceeded")
                for item in archive.infolist():
                    safe_member(item.filename)
                    if item.filename in names:
                        raise ValueError("Ambiguous scanner archive member")
                    names.add(item.filename)
                    if item.is_dir():
                        if remaining_members <= 0:
                            raise ValueError("Scanner archive member limit exceeded")
                        remaining_members -= 1
                        continue
                    if item.file_size > min(ARCHIVE_MEMBER_BYTES, remaining_bytes):
                        raise ValueError("Scanner archive member too large")
                    with archive.open(item) as entry:
                        visit(item.filename, BytesIO(member(entry)), depth + 1)
        elif is_gzip:
            with gzip.GzipFile(fileobj=stream) as archive:
                visit(name.removesuffix(".gz"), BytesIO(member(archive)), depth + 1)
        else:
            raise ValueError("Unsupported scanner archive format")

    for path in source.rglob("*"):
        if not path.is_symlink() and path.is_file():
            with path.open("rb") as stream:
                if path.stat().st_size > ARCHIVE_INPUT_BYTES:
                    signature = stream.read(6)
                    stream.seek(0)
                    if signature.startswith(
                        (b"PK", b"\x1f\x8b")
                    ) or path.name.lower().endswith(ARCHIVE_SUFFIXES):
                        raise ValueError("Scanner compressed input limit exceeded")
                visit(path.name, stream, 1)


def location(source, path):
    file, *members = path.split("!")
    return "!".join(
        [
            str(Path(file).resolve().relative_to(source.resolve())),
            *map(safe_member, members),
        ]
    )


def scan(binary, config, source, report, *, timeout):
    validate_expansion(source)
    result = subprocess.run(
        [
            str(binary),
            "dir",
            str(source),
            "--config",
            str(config.resolve()),
            "--redact=100",
            "--no-banner",
            "--report-format=json",
            "--report-path",
            str(report),
            "--max-archive-depth",
            str(ARCHIVE_DEPTH),
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return result.returncode, json.loads(report.read_text())


def verify_rules(binary, config):
    """A public-ID exception must still detect credentials in the same file."""
    with tempfile.TemporaryDirectory(prefix="predict-secret-controls-") as folder:
        root = Path(folder)
        source = root / "source/app/dashboard/opportunity_board.py"
        source.parent.mkdir(parents=True)
        public_id = "855f58fad5f0f14b" + "239f4f63df27998b"
        credential = hashlib.sha256(
            b"disposable secret scanner detection control"
        ).hexdigest()
        source.write_text(
            f'PUBLIC = ("the_odds_api", "{public_id}")\napi_key = "{credential}"\n'
        )
        example_name = "docs/examples/scanner-readiness-1/waiting.json"
        # Authored public values exercise the allowlist without local retained data.
        scope_digest = (
            "293fa8caabbe6d12038b95ea3dceb3572685adc622f7419d1f438e29b278bb65"
        )
        example = root / "source" / example_name
        example.parent.mkdir(parents=True)
        example.write_text(
            '"key": "' + scope_digest + '"\napi_key = "' + credential + '"\n'
        )
        review_name = "app/reviews/native/retained-1694c5363a2386593b8c44f1-v1.json"
        team = "f61f9daa-407b-4c46-96e8-feee19cd6f51"
        native = root / "source" / review_name
        native.parent.mkdir(parents=True)
        native.write_text(
            '"hockey_team": "' + team + '"\napi_key = "' + credential + '"\n'
        )
        finance_name = "tests/fixtures/l02-native-20261104.json"
        finance = root / "source" / finance_name
        finance.parent.mkdir(parents=True)
        event_ids = (
            "87d2b814c3f0d3691e9cebbf2de76295",
            "c75744790b7acf6260c78ba5e739c0e5",
        )
        finance.write_text(
            json.dumps([["the_odds_api", event_id] for event_id in event_ids])
            + f'\napi_key = "{credential}"\n'
            + f'api_key = "{event_ids[0]}"\n'
            + json.dumps(["the_odds_api", credential])
            + "\n"
        )
        board_name = "docs/examples/current-pregame-1/positive-board.json"
        selector = "0a109b585d8316c25b3f7ac36e86c2cae34b4db43277f260bea4b1b9f3a8de8a"
        (root / "source" / board_name).parent.mkdir(parents=True)
        (root / "source" / board_name).write_text(
            f'"id": "{selector}"\n"api_key": "{selector}"\n"api_key": "{credential}"\n'
        )
        nested = BytesIO()
        with zipfile.ZipFile(nested, "w") as archive:
            archive.writestr("settings.txt", f'api_key = "{credential}"\n')
        with zipfile.ZipFile(root / "source" / "outer.zip", "w") as archive:
            archive.writestr("inner.zip", nested.getvalue())
        expected = {
            ("app/dashboard/opportunity_board.py", 2),
            (example_name, 2),
            (review_name, 2),
            (finance_name, 2),
            (finance_name, 3),
            (finance_name, 4),
            (board_name, 2),
            (board_name, 3),
            ("outer.zip!inner.zip!settings.txt", 1),
        }
        report = root / "report.json"
        code, value = scan(binary, config, root / "source", report, timeout=30)
        if (
            code != 1
            or not isinstance(value, list)
            or len(value) != len(expected)
            or {
                (
                    location(root / "source", row["File"]),
                    row.get("StartLine"),
                )
                for row in value
            }
            != expected
        ):
            raise ValueError(
                "Secret scanner detection/exception controls failed; no source scan can qualify"
            )
    print(
        "Secret scanner controls: PASS; scoped exceptions, unlisted values and a nested credential checked"
    )


def main():
    config = Path(".gitleaks.toml")
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="test-results/quality")
    output = Path(parser.parse_args().output)
    output.mkdir(parents=True, exist_ok=True)
    if any(
        (output / name).exists() for name in ("gitleaks.json", "secret-metrics.json")
    ):
        raise ValueError(
            "Use fresh secret report paths; existing evidence is preserved"
        )
    stage = "scanner setup"
    try:
        stage = "exception policy review"
        review = re.search(r"Review after: (\d{4}-\d{2}-\d{2})", config.read_text())
        if not review or date.fromisoformat(review[1]) < date.today():
            raise ValueError("Secret exceptions require review")
        binary = Path(".local/ci-tools/gitleaks").resolve()
        stage = "detection controls"
        verify_rules(binary, config)
        with tempfile.TemporaryDirectory(prefix="predict-secrets-") as folder:
            source = Path(folder) / "source"
            raw_report = Path(folder) / "scanner.json"
            stage = "publishable file export"
            export(source, include_retained=False)
            stage = "gitleaks execution"
            code, findings = scan(binary, config, source, raw_report, timeout=120)
            stage = "gitleaks report validation"
            if not isinstance(findings, list) or code != int(bool(findings)):
                raise ValueError("Scanner exit status and finding report disagree")
            # Publish only validated location metadata. Raw findings stay
            # disposable even when parsing or sanitization fails.
            safe = []
            for row in findings:
                rule, start, end = (
                    row[key] for key in ("RuleID", "StartLine", "EndLine")
                )
                if (
                    not isinstance(rule, str)
                    or not re.fullmatch(r"[A-Za-z0-9_.-]+", rule)
                    or type(start) is not int
                    or type(end) is not int
                    or not 0 < start <= end
                ):
                    raise ValueError("Invalid scanner finding location")
                path = location(source, row["File"])
                safe.append(
                    dict(RuleID=rule, StartLine=start, EndLine=end, File=str(path))
                )
            (output / "gitleaks.json").write_text(json.dumps(safe, indent=2) + "\n")
            (output / "secret-metrics.json").write_text(
                json.dumps(
                    dict(
                        status="PASS" if code == 0 and not findings else "FAIL",
                        findings=len(findings),
                        severity=None,
                        tool="gitleaks 8.30.1",
                        scope="publishable current-tree export and bounded compressed members",
                        baseline=None,
                    ),
                    indent=2,
                )
                + "\n"
            )
            print(
                "Secret scan findings:",
                len(findings),
                "(redacted report; severity unavailable)",
            )
            return int(code != 0 or bool(findings))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        EOFError,
        zipfile.BadZipFile,
        subprocess.SubprocessError,
    ) as error:
        # Never copy arbitrary scanner output/exception text into published reports.
        reason = f"Secret scan unavailable during {stage} ({type(error).__name__}); inspect the secret-scan step"
        (output / "secret-metrics.json").write_text(
            json.dumps(
                dict(status="FAIL", findings=None, stage=stage, reason=reason), indent=2
            )
            + "\n"
        )
        print(reason)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
