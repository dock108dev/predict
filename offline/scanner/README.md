# Scanner preview

The Scanner HTTP API and worker here are checkout-only. With the quickstart
environment active, run this command from the repository root:

```sh
.venv/bin/python -m tests.sc04_preview --port 8799
```

Open [the loopback Scanner preview](http://127.0.0.1:8799/scanner). It uses
authored test responses and does not call providers. Its Scanner assets come
from the checkout. The installed image and wheel use the
[personal workspace](../../docs/personal-data-workspace.md), where `/scanner`
returns HTTP 410. [Scanner filters and manual tickets](../../docs/scanner-usage.md)
