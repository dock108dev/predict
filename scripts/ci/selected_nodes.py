"""Record pytest's final selection in the same process as the focused run."""

import json
from pathlib import Path


def pytest_collection_finish(session):
    report = Path(session.config.getoption("xmlpath"))
    with report.with_suffix(".nodes.json").open("x") as stream:
        json.dump([item.nodeid for item in session.items], stream, indent=2)
