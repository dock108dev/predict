# Predict

Version **0.2.0** adds read-only amount research, decision-visible cashflows and
size status, retained comparisons, and session navigation context.

The [personal server](https://predict.dock108.dev/) requires the existing owner
login. Hosted use needs no local `.env` or running app. Pushes to `main` deploy
through the focused private-beta CI path; [server and Mac setup](docs/hetzner.md) explains
the private deployment and optional local development.

Predict opens on **Dashboard**, where each upcoming bet shows observed venue
prices, sizes and the time they were seen. Other venue quotes are expandable.
Open a quote to see its captured prices and calculation inputs while keeping
your place on the board.

**Data** opens **Upcoming games**, with **Market history** and **Game scores**
for saved records and their evidence. **Experiments** opens the selected
campaign’s T−10 paper trades and results. Open the experiment audit to see
first decisions and skipped games.

Open **Collection controls** from the status area for Stop, Resume, source
pauses, credit usage and retention. The status area shows the latest accepted
odds receipt, the next scheduled pull and collection problems. The three
destinations and their exports read committed evidence. Scheduled collection
runs independently of the browser. See the [workspace guide](docs/personal-data-workspace.md)
for the current workflows.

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
use [Predict on port 8784](http://127.0.0.1:8784/). Dashboard shows committed
prices or an empty state on a fresh database. Saved odds remain available in Data.

For UI iteration with a real dev-server database and no local collectors, see
[local snapshot development](docs/local-ui-development.md).

## Collect prices

Set up [source configuration and credentials](docs/configuration.md#source-configuration)
before enabling collection. Start the data process with
`.venv/bin/python scripts/opportunity-board start --role data`.

Settings shows source health, spending, holds, Stop/Resume and source pauses.
[Start and stop individual roles](docs/configuration.md#start-and-stop) ·
[Storage ownership](docs/storage-ownership.md) · [Hetzner runbook](docs/hetzner.md)

## Testing and maintenance

[Development](docs/development.md#install-tools) explains the locked test
environment, including Node 24 for client checks.

```sh
.venv/bin/python -m pytest -q tests/test_ev09_asset_delivery.py
.venv/bin/python scripts/ci/affected.py --plan
.venv/bin/python scripts/ci/docs.py
```

Use affected tests for small changes; [CI](docs/CI.md) describes the broader
automated checks.

- [Calculation and fee policy](docs/benchmark-ev.md) · [Raw prices](docs/raw-prices.md)
- [Native trading sources and liquidity](docs/native-trading.md)
- [Checkout-only Scanner preview](offline/scanner/README.md)
- [Architecture, APIs, and module ownership](docs/architecture.md)
- [Acquisition and accounting](docs/acquisition.md) · [Data limitations](docs/market-data-gaps.md)
- [Security](docs/security.md) · [Failure recovery](docs/error-handling.md)
