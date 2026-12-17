"""Local web-child setup for the ordinary owner middleware and web supervisor."""

import os


if os.environ.get("REPLAY_LOCAL_WEB") == "1":
    from hmac import compare_digest
    from pathlib import Path
    import sys

    from scripts.ci import sitecustomize  # noqa: F401  # Install the inherited CI guard.
    from app.dashboard import owner_session
    from app.storage import store
    from tests.system_replay.fixture import PASSWORD, PASSWORD_HASH

    workdir = Path(os.environ["REPLAY_WORKDIR"]).resolve()
    store.ROOT = workdir

    def matches(password, password_hash):
        return compare_digest(password, PASSWORD.encode()) and compare_digest(
            password_hash, PASSWORD_HASH.encode()
        )

    implementation = owner_session.OwnerSessions

    class FixtureOwnerSessions(implementation):
        def __init__(self, credentials, database):
            check = owner_session.bcrypt_matches if sys.platform == "linux" else matches
            super().__init__(workdir / "predict-auth", database, check=check)

    if sys.platform != "linux":
        # libcrypt is supplied by the built Linux role. Local macOS uses
        # the disposable credential with the same owner-session middleware.
        owner_session.crypt = lambda: None
    owner_session.OwnerSessions = FixtureOwnerSessions
