"""One ordinary Polymarket slot can refresh an overdue first-page market."""

from datetime import timedelta

from app.storage.native_trading_views import OVERDUE_SECONDS


def prioritize(trader, due, selected, at):
    """Exchange one slot within a cohort. Give the displaced book first refusal next time."""
    trader.pmus_swap = None
    if not selected or not (trader.pmus_displaced or trader.pmus_overdue):
        return
    waiting = {row[2]: row for row in due}
    owed = waiting.get(trader.pmus_displaced)
    trader.pmus_displaced = None
    # Match the dispatch rotation. A provider slowdown can leave only the
    # first few slots usable. Never take a renewal or a main line's place.
    offset = trader.pmus_rotation % len(selected)
    indices = list(range(len(selected)))
    slots = {}
    for i in indices[offset:] + indices[:offset]:
        row = selected[i]
        if not trader._main_line(row[-1]) and (owed or not row[-1].keys() & set(trader.pmus_overdue)):
            slots.setdefault(row[3:5], i)

    if owed:
        # A local deferral leaves this debt in place until a real attempt,
        # stream coverage, expiry or a renewal removes it from the due set.
        trader.pmus_displaced = owed[2]
        i = slots.get(owed[3:5])
        if i is not None:
            if owed in selected:
                selected[selected.index(owed)] = selected[i]
            selected[i] = owed
        return
    for cid in trader.pmus_overdue:
        binding = trader.bindings.get(cid)
        if not binding or binding['venue'] != 'polymarket_us':
            continue
        key = binding['venue'], binding['event_id'], binding['market_id']
        row = waiting.get(key)
        if row is None or cid not in row[-1] or row in selected:
            continue
        attempted = trader.attempted.get(key)
        if attempted and at - attempted < timedelta(seconds=OVERDUE_SECONDS):
            continue
        i = slots.get(row[3:5])
        if i is not None:
            trader.pmus_swap = key, selected[i][2]
            selected[i] = row
            return
