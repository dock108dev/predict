"""Run the registered Node contracts with the offline runner's isolation."""

import argparse
import json
from pathlib import Path
import sys
import tempfile

from run_checks import ROOT, execute
from reporting import require_client_report
from validate_contract import validate


def inventory():
    clients = json.loads((ROOT / "scripts/ci/browser-suites.json").read_text())
    if not clients["required"]:
        raise ValueError("Empty client contract")
    return ["generated", *clients["required"]]


def validate_results(path):
    results = json.loads(path.read_text())
    if not isinstance(results, list) or [r["name"] for r in results] != inventory():
        raise ValueError("Client report differs from the required inventory")
    for result in results:
        if (
            result["status"] != "PASS"
            or type(result.get("exit_code")) is not int
            or result["exit_code"] != 0
        ):
            raise ValueError("Client contract did not pass")
        require_client_report(path.parent / (result["name"] + ".log"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or Path(tempfile.mkdtemp(prefix="predict-clients-"))
    print(f"Client reports: {output}", flush=True)
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("Use an empty client report directory")
    validate(ROOT)
    results = []
    for name in inventory():
        command = (
            [sys.executable, "scripts/build_stored_frontend.py", "--check"]
            if name == "generated"
            else ["node", str(ROOT / "tests" / name)]
        )
        results.append(execute(name, command, output))
    report = output / "clients.json"
    report.write_text(json.dumps(results, indent=2))
    validate_results(report)


if __name__ == "__main__":
    main()
