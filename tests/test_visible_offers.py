import asyncio
import threading
from unittest.mock import Mock, patch

import pytest

from app.dashboard.local_security import PublicRequestError
from app.dashboard.visible_offers import VisibleOffers
from app.storage.native_trading_views import VIEW_CHANNEL, VIEW_LIMIT, VIEW_TTL

A = "a" * 64
B = "b" * 64


def test_hints_are_bounded_ephemeral_and_cannot_supply_authority():
    async def run():
        publisher = VisibleOffers(None)
        for payload in ([], [A] * (VIEW_LIMIT + 1), A, {"ids": [A]}, [A, 5], [A.upper()], [B + ","]):
            with patch("app.dashboard.visible_offers.read_json", return_value=payload):
                with pytest.raises(PublicRequestError):
                    await publisher.report(None)
        with patch("app.dashboard.visible_offers.read_json", return_value=[A]):
            assert (await publisher.report(None)).status == 204
        assert not publisher.visible_ids()

    asyncio.run(run())


def test_short_lived_foreground_priority_survives_304_and_expires_without_heartbeat():
    async def run():
        publisher = VisibleOffers(Mock())
        publisher._notify = Mock()
        with patch("app.dashboard.visible_offers.monotonic", return_value=0) as clock:
            await publisher.note([A, A, B])
            await publisher.note([A, B])
            publisher._notify.assert_called_once_with((A, B))
            clock.return_value = 10
            await publisher.note([B])
            assert publisher.visible_ids() == (B, A)
            clock.return_value = VIEW_TTL
            assert publisher.visible_ids() == (B,)
            clock.return_value += 10
            assert publisher.visible_ids() == ()
            for page in range(5):
                await publisher.note([f"{page * VIEW_LIMIT + index:064x}" for index in range(VIEW_LIMIT)])
            assert len(publisher.visible_ids()) == 4 * VIEW_LIMIT

    asyncio.run(run())


def test_overlapping_tabs_consolidate_notices_and_never_write_source_rows():
    async def run():
        from unittest.mock import MagicMock, call
        connector = MagicMock()
        execute = connector.return_value.__enter__.return_value.execute
        entered, release = threading.Event(), threading.Event()

        def block(*args):
            entered.set()
            assert release.wait(5)

        execute.side_effect = block
        publisher = VisibleOffers(connector)
        one = asyncio.create_task(publisher.note([A]))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            await publisher.note([B])
            await publisher.note([B])
            assert execute.call_count == 1
            assert publisher.visible_ids() == (B, A)
        finally:
            release.set()
            await one
        assert execute.call_args_list == [call("SELECT pg_notify(%s, %s)", (VIEW_CHANNEL, cid)) for cid in (A, B)]

    asyncio.run(run())
