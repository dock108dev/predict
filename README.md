# Predict

Open [Paper Trading](docs/paper-trading.md) to review positive Markets offers,
independent checks, simulated purchases and trigger history.

The [personal server](https://predict.dock108.dev/) requires the existing owner
login. Open **Markets** for current prices, offer details and **Verify**,
**Games** for upcoming games and market comparisons, or **Paper Trading** for
simulated purchases, decisions and corrected results. **Admin** opens operations, sources
and storage, event mapping and the read-only database browser. [Workspace guide](docs/personal-data-workspace.md)

## Requirements and quickstart

Run these commands from the repository root. Predict requires Python 3.11 or
later. The quickstart uses Python 3.14 and PostgreSQL 16 tools for a new local
cluster. For an existing cluster, use tools matching its
[PostgreSQL major version](docs/development.md#ordinary-app-and-background-data).
The sample configuration leaves acquisition disabled.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -e '.[stream]'
config=.local/predict-current-config.json
mkdir -p .local
if [ ! -e "$config" ] && [ ! -L "$config" ]; then
    cp -n config/current.example.json "$config"
fi
.venv/bin/python scripts/opportunity-board check-config --current-config "$config"
```

With the sample, validation reports that native, aggregate and in-game
acquisition are disabled and lists NFL moneyline, spread and total. On a rerun
it reports the scope in your existing file. Resolve any validation error before
continuing. [Configuration and input requirements](docs/configuration.md#source-configuration)

```sh
scripts/project-postgres start
.venv/bin/python -m app.storage migrate
.venv/bin/python scripts/opportunity-board start --role app --port 8784
```

Open the loopback address printed by the launcher. If port 8784 is free,
use [Predict on port 8784](http://127.0.0.1:8784/). Markets shows committed
prices or an empty state on a fresh database. Saved odds remain available in Games.

For UI iteration with a real dev-server database and no local collectors, see
[local snapshot development](docs/local-ui-development.md).

## Collect prices

Set up [source configuration and credentials](docs/configuration.md#source-configuration)
before enabling collection. Start the data process with
`.venv/bin/python scripts/opportunity-board start --role data`.

Administration shows source health, spending, holds, Stop/Resume and source pauses.
[Start and stop individual roles](docs/configuration.md#start-and-stop)

## Development and release

Start with `.venv/bin/python scripts/ci/affected.py --plan` to preview checks
for local changes. Run it without `--plan` to execute the selection.
[Trace shared fixtures](docs/CI.md#selection-and-omissions) when a test
appears to be missing. For an incident, check [release readback](docs/CI.md#release-readback),
[collector ownership](docs/hetzner.md#collection-ownership-and-recovery)
and [off-host restore](docs/odds-archive-operations.md#off-host-restore)
before resuming work.

Use the [development guide](docs/development.md) for locked tools, affected
tests, frontend sources and disposable fixtures. Pushes to `main` can deploy
through the private [release workflow](docs/CI.md#personal-release).
[Server runbook](docs/hetzner.md) · [Architecture](docs/architecture.md)
