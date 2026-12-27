"""Reprice frozen paper purchases using pregame sportsbook probabilities only."""

from collections import Counter, defaultdict
from fractions import Fraction as F

from app.comparison import current_pregame as fair, main_risk, net_win
from app.comparison.pregame_valuation import decimal_display
from app.storage.current_rows import contract_id
from app.storage.store import stamp
from . import closing_receipts as receipts

VERSION = "scheduled-sportsbook-close-1"
DISQUALIFY = (
    "started",
    "live",
    "ended",
    "completed",
    "canceled",
    "cancelled",
    "postponed",
    "suspended",
    "delayed",
    "finalized",
)


def _display(value):
    return None if value is None else decimal_display(value, 12)


def _percent(value):
    return None if value is None else _display(100 * F(value))


def _books(values):
    return {k: _percent(v) for k, v in values.items()}


def _matches(row, proof):
    c = proof["contract"]
    line = row["line"] or None
    return (
        str(row["id"]) == proof["id"]
        and row["venue"] == proof["venue"]
        and row["execution_fee_revision"] == proof["fee_revision"]
        and row["execution_version"] == proof["calculation"]
        and row["execution_receipt"] == proof["execution_receipt"]
        and row["market_id"] == proof["native"]["native_market_id"]
        and row["outcome_id"] == proof["native"]["native_outcome_id"]
        and row["native_side"] == proof["native"]["native_side"]
        and c["contract_id"]
        == contract_id(dict(quote=dict(venue=proof["venue"], source=proof["native"])))
        and row["canonical_game_id"] == proof["game_id"]
        and row["family"] == c["family"]
        and row["period"] == c["period"] == "full_game"
        and row["league"] == c["league"]
        and row["side"] == c["selected_side"]
        and (F(line) if line else None)
        == (F(c["signed_line"]) if c["signed_line"] else None)
        and stamp(row["paper_finished_at"]) == stamp(proof["finished"])
        and stamp(proof["cutoff"])
        == min(stamp(proof["starts_at"]), stamp(c["starts_at"]))
        and proof["policy"] == fair.REFERENCE_POLICY
        and (
            proof["calculation"] == net_win.VERSION
            or main_risk.valid_terms(row, "execution_")
        )
        and all(
            F(proof[key]) == F(row["execution_modeled_" + col])
            for key, col in (
                ("quantity", "native_quantity"),
                ("price", "average_price"),
                ("fee", "fee_usd"),
            )
        )
    )


def _select(proof, prices, received):
    c = proof["contract"]
    family, side = c["family"], c["selected_side"]
    line = fair.target(family, side, c["signed_line"])
    pairs = []
    for n, q in enumerate(prices):
        if (
            q["settlement"] != "unverified"
            or fair.target(family, q["side"], q["line"]) != line
        ):
            raise ValueError("wrong line or settlement")
        facts = dict(
            q, period="game", phase="pregame", market=family, received_at=received
        )
        pairs.append(dict(facts=facts, id=n, revision=VERSION))
    return fair.select_reference(
        {proof["event_id"]: pairs},
        family=family,
        side=side,
        line=line,
        at=stamp(received),
        start=proof["cutoff"],
        include_required_prices=True,
    )


def _entry(row, proof):
    if not _matches(row, proof) or stamp(proof["entry_received"]) > stamp(
        proof["finished"]
    ):
        raise ValueError("wrong purchase")
    old = _select(proof, proof["entry_prices"], proof["entry_received"])
    cash = {k: F(v) for k, v in proof["cash"].items()}
    p = F(old["probability"])
    if (
        old["candidate_probabilities"] != proof["entry"]
        or p != F(row["execution_fair_probability"])
        or not 0 < p < 1
        or cash["cost"] <= 0
        or cash["expected"] != F(row["execution_modeled_expected_profit_usd"])
        or F(proof["quantity"]) * F(proof["price"]) + F(proof["fee"]) != cash["cost"]
        or cash["loss"] != -cash["cost"]
        or cash["cost"] != F(row["execution_modeled_stake_usd"])
        or cash["win"] != F(row["execution_modeled_win_profit_usd"])
        or cash["expected"] != p * cash["win"] + (1 - p) * cash["loss"]
        or cash["expected"] != F(row["execution_modeled_net_ev"]) * cash["cost"]
    ):
        raise ValueError("inconsistent entry")
    return cash


def _last(proof):
    cutoff = stamp(proof["cutoff"])
    last = None
    seen = {}
    if not proof["same_schedule"]:
        return dict(error="timing")
    for frame in sorted(proof["frames"], key=lambda x: stamp(x["received_at"])):
        at = stamp(frame["received_at"])
        if not stamp(proof["finished"]) < at < cutoff:
            continue
        if last and at == stamp(last["received_at"]) and frame != last:
            return dict(error="timing")
        if frame.get("error"):
            last = frame
            continue
        if (
            frame["event_id"] != proof["event_id"]
            or frame["teams"] != proof["teams"]
            or frame["league"] != proof["contract"]["league"]
            or stamp(frame["starts_at"]) != stamp(proof["starts_at"])
            or any(
                stamp(t) != stamp(proof["starts_at"])
                for t in frame.get("previous_start") or ()
            )
            or frame["phase"] != "pregame"
            or any(frame["status"].get(k) for k in DISQUALIFY)
            or not at <= stamp(frame["parsed_at"]) < cutoff
        ):
            return dict(error="timing")
        # A later receipt cannot revive a withdrawn price on the old
        # source clock, nor replace a newer observation with an older one.
        for q in frame["quotes"]:
            key = (q["venue"], q["side"])
            old = seen.get(key)
            source = stamp(q["source_at"]) if q["source_at"] else None
            if not q["available"]:
                seen[key] = at, None
            elif (
                old
                and source
                and (
                    source < old[0]
                    or source == old[0]
                    and old[1] != q["price_american"]
                )
            ):
                return dict(error="timing")
            elif source:
                seen[key] = source, q["price_american"]
        # Main-only discovery with a different total says nothing about an alternate.
        # Never look past a targeted omission, rejected update or an incomplete pair.
        if (
            frame["quotes"]
            or frame["alternates"]
            or proof["contract"]["family"] == "moneyline"
        ):
            last = frame
    return last or dict(error="missing_line" if proof["frames"] else "unavailable")


def _closing(proof, frame):
    prices = frame["quotes"]
    if not prices:
        return "missing_line", None
    at = stamp(frame["received_at"])
    valid = []
    for q in prices:
        if not q["available"]:
            continue
        if not q["source_at"] or stamp(q["source_at"]) > at:
            return "timing", None
        if stamp(q["source_at"]) > stamp(proof["finished"]):
            valid.append(q)
    fresh = [
        q
        for q in valid
        if stamp(proof["cutoff"]) - stamp(q["source_at"]) <= receipts.AGE
    ]
    try:
        return "available", _select(proof, fresh, frame["received_at"])
    except ValueError as err:
        if str(err) not in (
            "reference_exact_pair_unavailable",
            "reference_two_trusted_books_required",
        ):
            return "invalid_terms", None
    if len(fresh) < len(valid):
        return "stale", None
    if not valid and any(q["available"] for q in prices):
        return "timing", None
    return "insufficient_books", None


def reprice(cash, p):
    expected = p * cash["win"] + (1 - p) * cash["loss"]
    ev = expected / cash["cost"]
    change = ev - cash["expected"] / cash["cost"]
    return dict(
        close_pct=_percent(ev),
        change_pp=_percent(change),
        close_usd=_display(expected),
        expected_exact=str(expected),
        positive=ev > 0,
        improved=change > 0,
        threshold=net_win.rounded_ev(ev) >= net_win.MINIMUM_EV,
    )


def trade(row, proof, at):
    item = dict(
        status="unavailable",
        entry_pct=None,
        close_pct=None,
        change_pp=None,
        age_seconds=None,
        book=None,
        books={},
        entry_books={},
        books_changed=None,
        probability_pct=None,
        received_at=None,
        source_at=None,
        cutoff=row.get("kickoff"),
        positive=None,
        threshold=None,
        improved=None,
        venue=row["venue"],
        game=row["game"],
        selection=row["selection_label"],
        family=row["family"],
        line=row["line"] or None,
        proof=proof,
    )
    if (
        item["cutoff"]
        and stamp(item["cutoff"]) > stamp(at)
        and not (proof or {}).get("cutoff")
    ):
        return dict(item, status="awaiting")
    if not proof or not proof.get("cash"):
        return dict(item, status=(proof or {}).get("error", "unavailable"))
    try:
        cash = _entry(row, proof)
        item.update(
            entry_pct=_percent(cash["expected"] / cash["cost"]),
            entry_books=_books(proof["entry"]),
            cutoff=proof["cutoff"],
        )
        cutoff = stamp(proof["cutoff"])
        if cutoff > stamp(at):
            return dict(item, status="awaiting")
        if not proof["same_schedule"]:
            return dict(item, status="timing")
        if proof.get("error"):
            return dict(item, status=proof["error"])
        frame = _last(proof)
        if frame.get("error"):
            return dict(item, status=frame["error"])
        item["received_at"] = frame["received_at"]
        status, reference = _closing(proof, frame)
        if not reference:
            return dict(item, status=status)
        p = F(reference["probability"])
        sources = [q["source_at"] for q in reference["required_input_prices"]]
        books = reference["candidate_probabilities"]
        oldest = min(sources, key=stamp)
        common = books.keys() & proof["entry"].keys()
        common_delta = (
            min(F(books[b]) for b in common) - min(F(proof["entry"][b]) for b in common)
            if len(common) >= fair.MIN_TRUSTED_BOOKS
            else None
        )
        return dict(
            item,
            status=status,
            source_at=oldest,
            age_seconds=(cutoff - stamp(oldest)).total_seconds(),
            book=reference["book"],
            books=_books(books),
            books_changed=books.keys() != proof["entry"].keys(),
            probability_pct=_percent(p),
            probability_exact=str(p),
            common_book_change_pp=_percent(common_delta),
            **reprice(cash, p),
        )
    except receipts.BAD:
        return dict(item, status="invalid_terms")


def _metrics(pairs):
    supported = [(r, t) for r, t in pairs if t["status"] == "available"]
    n = len(supported)
    stake = sum(F(r["execution_modeled_stake_usd"]) for r, _ in supported)
    old = sum(F(r["execution_modeled_net_ev"]) for r, _ in supported)
    new = sum(
        F(t["expected_exact"]) / F(r["execution_modeled_stake_usd"])
        for r, t in supported
    )
    entry = sum(F(r["execution_modeled_expected_profit_usd"]) for r, _ in supported)
    close = sum(F(t["expected_exact"]) for _, t in supported)
    missing = Counter(
        t["status"] for _, t in pairs if t["status"] not in ("available", "awaiting")
    )
    elapsed = n + sum(missing.values())
    return dict(
        total=len(pairs),
        awaiting=len(pairs) - elapsed,
        elapsed=elapsed,
        matched=n,
        games=len({r["canonical_game_id"] for r, _ in supported}),
        coverage_pct=_percent(F(n, elapsed) if elapsed else None),
        missing=dict(missing),
        entry_pct=_percent(old / n if n else None),
        close_pct=_percent(new / n if n else None),
        change_pp=_percent((new - old) / n if n else None),
        weighted_entry_pct=_percent(entry / stake if n else None),
        weighted_close_pct=_percent(close / stake if n else None),
        weighted_change_pp=_percent((close - entry) / stake if n else None),
        entry_usd=_display(entry if n else None),
        close_usd=_display(close if n else None),
        stake_usd=_display(stake if n else None),
        positive=sum(t["positive"] for _, t in supported),
        improved=sum(t["improved"] for _, t in supported),
        threshold=sum(t["threshold"] for _, t in supported),
        negative=sum(F(t["expected_exact"]) < 0 for _, t in supported),
    )


def _groups(row, item):
    result = {k: row[k] for k in ("venue", "league", "family")}
    if item["entry_pct"] is not None:
        ev = F(row["execution_modeled_net_ev"]) * 100
        result["entry_ev"] = (
            "<3%" if ev < 3 else "3–<5%" if ev < 5 else "5–<10%" if ev < 10 else "10%+"
        )
    if item["cutoff"] and row["paper_finished_at"]:
        lead = (stamp(item["cutoff"]) - stamp(row["paper_finished_at"])).total_seconds()
        result["lead"] = (
            "<1h"
            if lead < 3600
            else "1–<6h"
            if lead < 21600
            else "6–<24h"
            if lead < 86400
            else "24h+"
        )
    if item["status"] == "available":
        age = item["age_seconds"]
        result["age"] = "<5m" if age < 300 else "5–<10m" if age < 600 else "10–15m"
        result["books"] = str(len(item["books"]))
    return result


def summarize(rows, proofs, at):
    trades = {str(r["id"]): trade(r, proofs.get(str(r["id"])), at) for r in rows}
    if len(trades) != len(rows):
        raise ValueError("duplicate paper purchase")
    groups = defaultdict(lambda: defaultdict(list))
    pairs = []
    for r in rows:
        t = trades[str(r["id"])]
        pairs.append((r, t))
        for group, key in _groups(r, t).items():
            groups[group][key].append((r, t))
    settled = [
        (r, t)
        for r, t in pairs
        if t["status"] == "available" and r["grade_state"] in ("win", "loss")
    ]
    totals = _metrics(settled)
    stake = sum(F(r["grade_staked_usd"]) for r, _ in settled)
    actual = sum(F(r["grade_pnl_usd"]) for r, _ in settled)
    games = Counter(r["canonical_game_id"] for r in rows)
    return dict(
        _metrics(pairs),
        version=VERSION,
        trades=trades,
        correlated_games={k: n for k, n in games.items() if n > 1 and k},
        settled=dict(
            n=len(settled),
            entry_usd=totals["entry_usd"],
            close_usd=totals["close_usd"],
            stake_usd=totals["stake_usd"],
            actual_usd=_display(actual if settled else None),
            roi_pct=_percent(actual / stake if stake else None),
        ),
        breakdowns={
            k: {label: _metrics(part) for label, part in values.items()}
            for k, values in groups.items()
        },
    )


def read(db, *, run_id, through, at, rows):
    ids = [int(r["id"]) for r in rows]
    if any(
        r["run_id"] != run_id
        or r["paper_status"] != "filled"
        or int(r["id"]) > int(through)
        for r in rows
    ):
        raise ValueError("mismatched purchase selection")
    return summarize(rows, receipts.collect(db, run_id, ids, at), at)
