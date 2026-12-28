"""Deterministic whole ladders with independent integer fee and stake arithmetic."""

from fractions import Fraction as F
from hashlib import sha256
import json

from tests.test_main_risk import independent
from tests.test_net_win import AT, book


def cashflows(venue, cents):
    for count in range(1, 101):
        amount, _ = independent(venue, cents, 100, count)
        if amount > 100000:
            return count - 1, F(independent(venue, cents, 100, count - 1)[0], 10000)
    raise AssertionError("Oversized fixture")


def ladder(
    game, family, venue, *, main="-.12", peak=None, anchor=None, width=22, shift=0
):
    base = F(anchor or ("-11.5" if family == "spread" else "220.5"))
    result = []
    for offset in range(-width, width + 1):
        line = str(base + offset)
        selection = "home" if family == "spread" else "over"
        cents = 50 + (offset if selection == "home" else -offset) + shift
        quantity, cost = cashflows(venue, cents)
        # Specify synthetic fair probabilities via the independent fee model.
        ev = F(".055") if offset == peak else F(main) - F(abs(offset), 10000)
        if game.startswith("fixture-") and offset == -18:
            ev = F(".01")
        probability = (1 + ev) * cost / quantity
        receipt = book(venue, (str(F(cents, 100)), 99), step="1")
        receipt["contract"].update(
            family=family, selected_side=selection, signed_line=line, league="NBA"
        )
        key = sha256(f"{game}-{venue}-{family}-{line}".encode()).hexdigest()
        result.append(
            dict(
                id=key,
                book=receipt,
                probability=str(probability),
                active=True,
                league="NBA",
                line=line,
                anchor=str(base),
                reference_at=AT,
                reference_until=receipt["valid_until"],
                reference_book="fixture",
                role="alternate" if offset else "main",
                family=family,
                venue=venue,
                selection=selection,
                period="full_game",
            )
        )
    return result


def frozen():
    for n, trigger in enumerate(
        ("-.06", "-.09", "-.12", "-.125", "-.08", "-.115", "-.055", "-.135")
    ):
        game = f"fixture-{n}"
        split = "development" if n < 3 else "held_out"
        venue = "kalshi" if n % 2 else "polymarket_us"
        for move in range(2 if n in (2, 5, 6) else 1):
            spread = ladder(
                game,
                "spread",
                venue,
                main=trigger,
                peak=(13, -7, None, -14, 12, 15, -5, 22)[n],
                anchor="-10.5" if move else "-11.5",
                shift=move,
            )
            totals = ladder(
                game,
                "total",
                venue,
                main=trigger,
                peak=(17, None, 6, 19, 16, -20, -12, -21)[n],
                shift=move,
            )
            if n == 5 and not move:
                spread[2]["probability"] = None
                totals[8]["active"] = False
            if n == 6 and not move:
                del totals[30]
                spread[10]["reference_until"] = AT
            yield dict(
                game=game,
                at="2026-11-27T23:50:02Z" if move else AT,
                split=split,
                sides=spread + totals,
            )


if __name__ == "__main__":
    print(json.dumps(list(frozen()), sort_keys=True, separators=(",", ":")))
