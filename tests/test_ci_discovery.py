"""Qualify the catalog against disposable pytest discovery and real JUnit."""

import json
import subprocess
import sys

import pytest

from tests.ci_support import load


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    module = load("validate_contract")
    for name, value in {
        "REGISTERED_SQL": [],
        "DA_SEPARATION_SQL": [],
        "SQL_MODULES": set(),
        "SQL_BROWSER": set(),
        "MIXED_SQL": {},
    }.items():
        monkeypatch.setattr(module.lanes, name, value)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_unit.py").write_text("def test_ok(): pass\n")
    (tests / "test_client.cjs").write_text("console.log('PASS')\n")
    ci = tmp_path / "scripts/ci"
    ci.mkdir(parents=True)
    (ci / "browser-suites.json").write_text(
        json.dumps(dict(required=["test_client.cjs"], deferred={}))
    )
    (ci / "suites.json").write_text(
        json.dumps([dict(name="unit", tests=["tests/test_unit.py"])])
    )
    (ci / "python-policy.json").write_text(
        json.dumps(dict(deferred={}, archival_nodes={}, quality=[]))
    )
    return module


def test_unregistered_parameterized_module_then_compare_real_execution(
    tmp_path, catalog
):
    (tmp_path / "tests/test_visible_offers.py").write_text(
        'import pytest\n@pytest.mark.parametrize("value", [1, 2])\n'
        "def test_visible(value): assert value > 0\n"
    )
    collected = tmp_path / "collected.txt"
    command = [sys.executable, "-m", "pytest", "-q"]
    with collected.open("w") as output:
        subprocess.run(
            [*command, "--collect-only"], cwd=tmp_path, stdout=output, check=True
        )
    with pytest.raises(ValueError, match="classification drift.*test_visible_offers"):
        catalog.validate(tmp_path, collected)
    registered = ["tests/test_unit.py", "tests/test_visible_offers.py"]
    (tmp_path / "scripts/ci/suites.json").write_text(
        json.dumps([dict(name="unit", tests=registered)])
    )
    catalog.validate(tmp_path, collected)
    nodes = catalog.collected_nodes(collected)
    assert set(nodes) == {
        "tests/test_unit.py::test_ok",
        "tests/test_visible_offers.py::test_visible[1]",
        "tests/test_visible_offers.py::test_visible[2]",
    }
    report = tmp_path / "junit.xml"
    evidence = load("required_evidence")
    subprocess.run(
        [*command, "--junitxml", report, *registered], cwd=tmp_path, check=True
    )
    assert (
        evidence.validate_focused_junit(report, registered, {}, collected=nodes)[
            "tests"
        ]
        == 3
    )
    # Both module names still appear in this green report, but a parameter is missing.
    subprocess.run(
        [
            *command,
            "--junitxml",
            report,
            *registered,
            "--deselect=tests/test_visible_offers.py::test_visible[2]",
        ],
        cwd=tmp_path,
        check=True,
    )
    with pytest.raises(ValueError, match=r"missing=.*test_visible\[2\]"):
        evidence.validate_focused_junit(report, registered, {}, collected=nodes)


def test_only_documented_deferred_replays_can_be_absent(tmp_path, catalog):
    (tmp_path / "tests/test_saved.py").write_text("def test_replay(): pass\n")
    collected = tmp_path / "collected.txt"
    collected.write_text("tests/test_unit.py::test_ok\n\n1 test collected in 0.01s\n")
    policy = dict(
        deferred={"tests/test_saved.py": "Requires owner capture"},
        quality=[],
        archival_nodes={},
    )
    path = tmp_path / "scripts/ci/python-policy.json"
    path.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match="Default collection drift.*test_saved"):
        catalog.validate(tmp_path, collected)
    conftest = tmp_path / "tests/conftest.py"
    conftest.write_text("HISTORICAL_REPLAYS = {'test_saved.py'}\n")
    catalog.validate(tmp_path, collected)
    conftest.write_text("HISTORICAL_REPLAYS = {'test_unit.py'}\n")
    with pytest.raises(ValueError, match="Unexplained default exclusions.*test_unit"):
        catalog.validate(tmp_path, collected)
    policy["deferred"]["tests/test_saved.py"] = " "
    path.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match="Unexplained Python omission"):
        catalog.validate(tmp_path, collected)


def test_mixed_sql_classes_browser_and_integration_need_real_owners(tmp_path, catalog):
    (tmp_path / "tests/test_unit.py").write_text(
        "def test_ok(): pass\n@skipUnless(SOCKET, 'Disposable SQL')\n"
        "class Storage:\n    def test_row(self): pass\n"
    )
    for directory in ["integration_tests", "browser_tests"]:
        (tmp_path / directory).mkdir()
        (tmp_path / directory / "test_example.py").write_text("def test_read(): pass\n")
    collected = tmp_path / "collected.txt"
    collected.write_text(
        "tests/test_unit.py::test_ok\ntests/test_unit.py::Storage::test_row\n"
        "integration_tests/test_example.py::test_read\nbrowser_tests/test_example.py::test_read\n"
        "\n4 tests collected in 0.01s\n"
    )
    with pytest.raises(ValueError, match="Missing integration_tests SQL owner"):
        catalog.validate(tmp_path, collected)
    catalog.lanes.REGISTERED_SQL.append("integration_tests")
    with pytest.raises(ValueError, match="Missing disposable SQL owner.*Storage"):
        catalog.validate(tmp_path, collected)
    catalog.lanes.REGISTERED_SQL.append("tests/test_unit.py::Storage")
    catalog.lanes.MIXED_SQL["tests/test_unit.py"] = ("Storage",)
    catalog.lanes.SQL_BROWSER.add("browser_tests/test_example.py")
    catalog.validate(tmp_path, collected)
    catalog.lanes.REGISTERED_SQL.append("tests/test_unit.py::Storage::test_ro")
    with pytest.raises(ValueError, match="Uncollected lane targets.*test_ro"):
        catalog.validate(tmp_path, collected)


def test_archival_prefix_cannot_deselect_portable_sibling(tmp_path, catalog):
    (tmp_path / "tests/test_unit.py").write_text(
        "def test_old(): pass\ndef test_old_fix(): pass\n"
    )
    (tmp_path / "scripts/ci/python-policy.json").write_text(
        json.dumps(
            dict(
                deferred={},
                archival_nodes={"tests/test_unit.py::test_old": "Archived replay"},
                quality=[],
            )
        )
    )
    collected = tmp_path / "collected.txt"
    collected.write_text(
        "tests/test_unit.py::test_old\ntests/test_unit.py::test_old_fix\n\n2 tests collected in 0.01s\n"
    )
    with pytest.raises(ValueError, match="Exclusion prefix.*test_old_fix"):
        catalog.validate(tmp_path, collected)


def test_sql_registration_cannot_disappear_into_deferred_tests(tmp_path, catalog):
    module = "tests/test_durable_storage.py"
    (tmp_path / module).write_text("def test_commit(): pass\n")
    (tmp_path / "scripts/ci/python-policy.json").write_text(
        json.dumps(
            dict(
                sql={module: "Required transactional rollback"},
                deferred={},
                archival_nodes={},
                quality=[],
            )
        )
    )
    with pytest.raises(
        ValueError, match="SQL registration drift.*test_durable_storage"
    ):
        catalog.validate(tmp_path)
    catalog.lanes.SQL_MODULES.add(module)
    catalog.validate(tmp_path)


def test_sql_deselection_cannot_hide_same_prefix_portable_class(tmp_path, catalog):
    catalog.lanes.REGISTERED_SQL.append("tests/test_unit.py::Storage")
    catalog.lanes.MIXED_SQL["tests/test_unit.py"] = ("Storage",)
    collected = tmp_path / "collected.txt"
    collected.write_text(
        "tests/test_unit.py::Storage::test_save\n"
        "tests/test_unit.py::StorageOffline::test_no_database\n"
        "\n2 tests collected in 0.01s\n"
    )
    with pytest.raises(ValueError, match="Exclusion prefix.*StorageOffline"):
        catalog.validate(tmp_path, collected)
