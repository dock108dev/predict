"""Shared local Git and source-file audit helpers."""
import os
from pathlib import Path


def git_executable():
    # The ordinary launcher has a minimal PATH. Prefer the installed standalone
    # Git, whose ignore checks do not depend on Xcode's first-run license state.
    import shutil
    for candidate in ('/opt/homebrew/bin/git','/usr/local/bin/git'):
        if Path(candidate).is_file() and os.access(candidate,os.X_OK):return candidate
    return shutil.which('git') or 'git'

def candidate_files(root):
    """Explicit public source allowlist for manifests and source archives."""
    root=Path(root)
    for base in ('app','tests','integration_tests','scripts','docs'):
        for path in sorted((root/base).rglob('*')):
            relative=path.relative_to(root)
            if (path.is_file() and not path.is_symlink()
                and not any(part.startswith('.') or part=='__pycache__' for part in relative.parts)
                and path.suffix in ('.py','.js','.cjs','.html','.css','.json','.md','.sh')):
                yield path


def paid_prompt():
    from .current_policy import RETIRED_ODDS_REASON

    raise SystemExit(RETIRED_ODDS_REASON)
