"""Compare verified Trivy evidence without disclosing rows or private decisions."""

from collections import defaultdict, namedtuple
from datetime import UTC, datetime

import image_advisories as scan


TARGETS = {
    **{role: (f"{role} runtime", "Application") for role in scan.ROLES},
    "postgres": ("PostgreSQL runtime", "Database"),
    "base-dependencies": ("Python supplier", "Application"),
    "base-uv": ("uv build tool", "Build"),
}
HIGH = {"HIGH", "CRITICAL"}
Scope = namedtuple("Scope", "target id package version severity fix")


def family(target):
    return {"postgres": "postgres", "base-uv": "uv"}.get(target, "python")


def scope(target, item):
    row = Scope(
        target,
        item["VulnerabilityID"],
        item["PkgName"],
        item["InstalledVersion"],
        item["Severity"],
        item.get("FixedVersion", ""),
    )
    if (
        not all(isinstance(v, str) and v.strip() for v in row[:-1])
        or row.target not in TARGETS
        or row.severity not in scan.SEVERITIES
        or not isinstance(row.fix, str)
        or (row.fix and not row.fix.strip())
    ):
        raise ValueError("Incomplete image finding")
    return row


def _signals(values):
    if not isinstance(values, dict) or any(
        not isinstance(advisory, str)
        or not advisory.strip()
        or not isinstance(flags, dict)
        or flags.keys() - {"exploited", "mitigation", "exposure"}
        or not isinstance(flags.get("exploited", False), bool)
        or any(
            not isinstance(flags[key], str) or not flags[key].strip()
            for key in ("mitigation", "exposure")
            if key in flags
        )
        for advisory, flags in values.items()
    ):
        raise ValueError("Invalid review signals")
    return values


def _decisions(context, now):
    if (
        not isinstance(context, dict)
        or context.keys() - {"decisions", "signals"}
        or not isinstance(context.get("decisions"), list)
    ):
        raise ValueError("Invalid private review")
    decisions = {}
    for entry in context["decisions"]:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(k), str) for k in Scope._fields
        ):
            raise ValueError("Incomplete review scope")
        row = Scope(*(entry[k] for k in Scope._fields))
        try:
            expires = datetime.fromisoformat(entry["expires"])
            if (
                row in decisions
                or expires.tzinfo is None
                or entry["status"]
                not in ("accepted", "monitor", "not_affected", "open", "investigating")
                or not all(
                    isinstance(entry[k], str) and entry[k].strip()
                    for k in ("rationale", "owner", "triggers")
                )
            ):
                raise ValueError
            flags = _signals({row.id: entry.get("signals", {})})[row.id]
            status = "expired" if now >= expires else entry["status"]
            decisions[row] = status, flags
        except (KeyError, ValueError, TypeError):
            decisions[row] = "invalid", {}
    return decisions, _signals(context.get("signals", {}))


def _changes(row, prior):
    if row in prior:
        return set()
    exact = {old for old in prior if old[:4] == row[:4]}
    reasons = set()
    if not exact:
        if row.target in scan.ROLES and any(
            old.target == "base-dependencies" for old in prior
        ):
            reasons.add("new runtime match for a supplier advisory")
        elif row.severity in HIGH:
            reasons.add(
                "changed package, version or target" if prior else "new advisory"
            )
        if row.fix and reasons:
            reasons.add("fix candidate listed")
    else:
        same_level = any(old.severity == row.severity for old in exact)
        if not same_level:
            reasons.add("severity changed")
        if same_level or all(old.fix != row.fix for old in exact):
            reasons.add("new fix candidate" if row.fix else "fix no longer listed")
    return reasons


def _next_step(reasons):
    if "known exploitation" in reasons:
        return "escalate immediately and check mitigations"
    if "critical without a listed patch" in reasons:
        return "prioritize exposure checks and temporary mitigations"
    if reasons.intersection({"new fix candidate", "fix candidate listed"}):
        return "qualify the vendor fix and rescan"
    if "mitigation candidate" in reasons:
        return "verify the mitigation"
    if reasons.intersection({"expired decision", "invalid decision"}):
        return "reassess exposure before relying on any decision"
    return "assess applicability and mitigations"


def review(rows, previous=None, *, context=None, now=None):
    """Return safe summary lines and the subset warranting an annotation."""
    current = {scope(*row) for row in rows}
    prior = defaultdict(set)
    for entry in previous or ():
        row = scope(*entry)
        prior[row.id].add(row)
    decisions, signals = {}, {}
    previous_scope = defaultdict(set)
    if context is not None:
        decisions, signals = _decisions(context, now or datetime.now(UTC))
        for row in decisions:
            previous_scope[row.id].add(row)

    actions = defaultdict(set)
    queue = set()
    reviewed = 0
    for row in current:
        # A matching decision cannot erase an observed change since the last scan.
        reasons = _changes(row, prior[row.id]) if previous is not None else set()
        status, seen = decisions.get(row, (None, {}))
        flags = signals.get(row.id, {})
        if status in ("expired", "invalid"):
            reasons.add(status + " decision")
        elif status and flags == seen and not reasons:
            if status in ("investigating", "open"):
                queue.add(row.target)
            else:
                reviewed += 1
            continue
        elif flags != seen and not any(flags.values()):
            reasons.add("review signals changed")
        if not status and previous_scope[row.id]:
            reasons.update(_changes(row, previous_scope[row.id]))
        if flags.get("exploited"):
            reasons.add("known exploitation")
        if flags.get("mitigation"):
            reasons.add("mitigation candidate")
        if flags.get("exposure"):
            reasons.add("exposure changed")
        if context is not None and not reasons and row.severity in HIGH:
            reasons.add("missing decision")
        if reasons:
            if row.severity == "CRITICAL":
                reasons.add(
                    "critical" if row.fix else "critical without a listed patch"
                )
            actions[row.target].update(reasons)

    present = {row[:4] for row in current}
    missing = {
        row.target
        for group in prior.values()
        for row in group
        if row.severity in HIGH and row[:4] not in present
    }
    unpatched = {
        row.target for row in current if row.severity == "CRITICAL" and not row.fix
    }
    warnings = []
    lines = []
    for target, (label, owner) in TARGETS.items():
        if target in actions:
            reasons = actions[target]
            warnings.append(
                f"{label} — {', '.join(sorted(reasons))}. {owner} and security reviewers should {_next_step(reasons)}."
            )
        elif target in unpatched and context is None and previous is None:
            lines.append(
                f"{label} — critical without a listed patch. {owner} and security reviewers should check exposure and mitigations."
            )
        if target in queue:
            lines.append(
                f"{label} — {owner} and security reviewers have open follow-up."
            )
    if missing:
        labels = ", ".join(TARGETS[t][0] for t in sorted(missing))
        lines.append(
            f"Prior high or critical matches no longer reported in {labels}. Verify any remediation privately."
        )
    if reviewed:
        lines.append(f"Package matches with current private reviews — {reviewed}.")
    if context is None and any(row.severity in HIGH for row in current):
        lines.append("Private decisions unknown. See the security review queue.")
    if previous is None:
        lines.append(
            "Scan comparison unavailable. Changes since the prior scan are unknown."
        )
    elif not warnings:
        lines.append("No new action identified in the compared scan rows.")
    return warnings + lines, warnings
