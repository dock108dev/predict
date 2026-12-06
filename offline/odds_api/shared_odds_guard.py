"""Require explicit in-process fixture transport for historical Odds API examples."""
from functools import wraps

import httpx

from app.collection.current_policy import RETIRED_ODDS_REASON


def require_mock_transport(transport):
    if type(transport) is not httpx.MockTransport:
        raise ValueError(RETIRED_ODDS_REASON)


def shared_capture(function):
    @wraps(function)
    async def guarded(*args, **kwargs):
        require_mock_transport(kwargs.get('transport'))
        return await function(*args, **kwargs)
    return guarded
