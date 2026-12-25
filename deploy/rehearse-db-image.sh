#!/usr/bin/env bash
# Retain the documented checkout command for same-major image rehearsals.
set -euo pipefail
umask 077
python=python3
if [[ -x .venv/bin/python ]]; then python=.venv/bin/python; fi
exec "$python" -B -m scripts.rehearse_db_image "${1:?Pass the previous postgres:16-bookworm image including its digest}"
