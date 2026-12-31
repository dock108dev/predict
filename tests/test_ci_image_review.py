"""Public action summaries use exact evidence, with optional local decisions."""

from datetime import datetime, timezone

import pytest

from tests.ci_support import load

review = load("image_review").review
NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
ROW = dict(
    VulnerabilityID="private-id",
    PkgName="private-package",
    InstalledVersion="private-version",
    Severity="HIGH",
    Description="private-text\n::error::injected",
)
DECISION = dict(
    target="web",
    id="private-id",
    package="private-package",
    version="private-version",
    fix="",
    severity="HIGH",
    owner="private-owner",
    rationale="private-impact",
    triggers="private-controls",
    status="monitor",
    expires="2027-01-01T00:00:00Z",
)


def rows(target="web", **updates):
    return [(target, {**ROW, **updates})]


def check(current, previous=None, context=None):
    lines, warnings = review(current, previous, context=context, now=NOW)
    text = "\n".join(lines)
    assert set(warnings) <= set(lines)
    assert "private-" not in text and "::" not in text
    return text, warnings


def test_first_run_does_not_infer_a_change_or_acceptance():
    critical = rows("postgres", Severity="CRITICAL")
    text, warnings = check(critical)
    assert not warnings
    assert "comparison unavailable" in text and "decisions unknown" in text
    assert "critical without a listed patch" in text and "Database" in text
    assert "No new action" not in text
    text, warnings = check(critical, context={"decisions": []})
    assert "missing decision" in warnings[0] and "new advisory" not in text


@pytest.mark.parametrize(
    "current, previous, reason",
    [
        (rows(), [], "new advisory"),
        (rows("collector"), rows("web"), "changed package"),
        (rows("archive"), rows("base-dependencies"), "supplier advisory"),
        (rows("base-uv"), [], "uv build tool"),
        (rows("postgres", Severity="CRITICAL"), [], "critical without a listed patch"),
        (rows(InstalledVersion="2"), rows(), "changed package"),
        (rows(InstalledVersion="2", FixedVersion="private-fix"), rows(), "rescan"),
        (rows(PkgName="different"), rows(), "changed package"),
        (rows(VulnerabilityID="replacement"), rows(), "new advisory"),
        (rows(Severity="CRITICAL"), rows(), "severity changed"),
        (rows(), rows(FixedVersion="private-fix"), "fix no longer listed"),
    ],
)
def test_exact_changes_before_grouping(current, previous, reason):
    _, warnings = check(current, previous)
    assert len(warnings) == 1 and reason in warnings[0]
    text, warnings = check(current, current)
    assert not warnings and "No new action" in text and "decisions unknown" in text


def test_no_warning_for_lower_supplier_or_disappearance():
    assert not check(rows("base-dependencies", Severity="LOW"), [])[1]
    text, warnings = check([], rows("archive"))
    assert not warnings and "no longer reported in archive runtime" in text
    assert "Verify any remediation" in text


def test_fix_reaches_reviewer_then_stays_open_until_reassessed():
    fixed = rows(FixedVersion="private-fix")
    context = {"decisions": [DECISION]}
    for previous in (None, rows(), fixed):
        _, warnings = check(fixed * 2, previous, context)
        assert len(warnings) == 1
        assert "new fix candidate" in warnings[0]
        assert "Application and security" in warnings[0] and "rescan" in warnings[0]
    acknowledged = dict(DECISION, fix="private-fix", status="open")
    text, warnings = check(fixed, fixed, {"decisions": [acknowledged]})
    assert not warnings and "open follow-up" in text
    assert (
        "expired decision"
        in check(
            fixed, fixed, {"decisions": [dict(acknowledged, expires=NOW.isoformat())]}
        )[1][0]
    )


@pytest.mark.parametrize(
    "status", ["monitor", "accepted", "not_affected", "investigating"]
)
def test_exact_decision_cannot_hide_reappearance_or_a_new_role(status):
    context = {"decisions": [dict(DECISION, status=status)]}
    text, warnings = check(rows(), rows(), context)
    assert not warnings
    assert (
        "open follow-up" if status == "investigating" else "current private reviews"
    ) in text
    assert "new advisory" in check(rows(), [], context)[1][0]
    _, warnings = check(rows() + rows("collector"), rows(), context)
    assert len(warnings) == 1 and "collector runtime" in warnings[0]


@pytest.mark.parametrize(
    "changes",
    [
        {"triggers": ""},
        {"rationale": "  "},
        {"owner": None},
        {"expires": "2099-01-01"},
        {"expires": "invalid"},
        {"status": "ignored"},
    ],
)
def test_invalid_decisions_and_conflicting_records_need_review(changes):
    for decisions in (
        [dict(DECISION, **changes)],
        [DECISION, dict(DECISION, status="open")],
    ):
        assert (
            "invalid decision" in check(rows(), rows(), {"decisions": decisions})[1][0]
        )


@pytest.mark.parametrize(
    "signals, reason",
    [
        ({"exploited": True}, "escalate immediately"),
        ({"mitigation": "private-vendor-note"}, "verify the mitigation"),
        ({"exposure": "private-recheck"}, "exposure changed"),
    ],
)
def test_manual_trigger_even_below_high_until_exact_acknowledgment(signals, reason):
    low = rows(Severity="LOW")
    decision = dict(DECISION, severity="LOW")
    context = {"signals": {"private-id": signals}, "decisions": [decision]}
    assert reason in check(low, low, context)[1][0]
    context["decisions"] = [dict(decision, signals=signals, status="investigating")]
    text, warnings = check(low, low, context)
    assert not warnings and "open follow-up" in text


@pytest.mark.parametrize(
    "bad",
    [
        {"decisions": [], "signls": {}},
        {"decisions": [], "signals": {"private-id": {"exploited": "false"}}},
        {"decisions": [{"target": "web"}]},
    ],
)
def test_malformed_review_cannot_suppress_a_finding(bad):
    with pytest.raises(ValueError, match="review"):
        check(rows(), rows(), bad)
