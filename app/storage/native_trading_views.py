"""Transient Dashboard demand shared by the web and collector roles."""

import re

VIEW_CHANNEL = "predict_native_view"
VIEW_LIMIT = 60
VIEW_CAPACITY = 4 * VIEW_LIMIT
VIEW_TTL = 30  # Three foreground heartbeat intervals in seconds.


def valid_view_ids(ids):
    return (isinstance(ids, list) and 1 <= len(ids) <= VIEW_LIMIT
            and all(isinstance(cid, str) and re.fullmatch("[a-f0-9]{64}", cid) for cid in ids))


def merge_view_deadlines(previous, ids, now):
    """Retain the latest view first, bounded by four open Dashboard streams."""
    latest = dict.fromkeys(ids, now + VIEW_TTL)
    for cid, deadline in previous.items():
        if len(latest) >= VIEW_CAPACITY:
            break
        if deadline > now:
            latest.setdefault(cid, deadline)
    return latest


# Only the server-side default page emits this prefix. Browser demand accepts
# plain contract IDs only. A notice never carries a price or execution proof.
RANKED_PREFIX = 'pmus-ranked:'
RANKED_TTL = 90
# A five-minute threshold repeatedly refreshed the same leaders at the
# expense of discovery. Reserve substitutions for hour-old exchange prices.
OVERDUE_SECONDS = 60 * 60
