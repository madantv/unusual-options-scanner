# Local setup on macOS

This project uses Schwab market data and JSON state files. It is separate from
`options_scanner`, which uses Tradier and SQLite. The local environment uses
Python 3.12. No database server or migration is needed.

## Install

From this repository, with `uv` available:

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

The bootstrap created a private, gitignored `.env` from `.env.example`, with:

```text
SCANNER_MODE=mock
DATA_DIR=data/mock
UOA_MOCK_CYCLES=5
DISCORD_UNUSUAL_OPTIONS_WEBHOOK=
DISCORD_PREMARKET_WEBHOOK=
```

The other example settings are preserved. `.env.example` remains the Railway
configuration template. Keep actual credentials only in the local `.env` or your
service's environment variables.

## Run locally

The application reads environment variables; it does **not** load `.env` itself.
Use `uv` to load it explicitly. For a bounded mock run with notifications disabled:

```sh
SCANNER_MODE=mock UOA_MOCK_CYCLES=5 DATA_DIR=data/mock \
DISCORD_UNUSUAL_OPTIONS_WEBHOOK= DISCORD_PREMARKET_WEBHOOK= \
uv run --no-project --env-file .env -- .venv/bin/python -m app.main
```

This runs five synthetic cycles, then exits. It does not authenticate with Schwab
or publish to Discord. Mock state is isolated under `data/mock/`; it must not be
used as live market history. The bootstrap smoke log is `data/mock/bootstrap.log`.

The default universe comes from `.env.example`. The current application also
always includes CSCO, HPE, and SPX even when `UOA_CORE_UNIVERSE` is overridden.

## Validate

```sh
uv pip check --python .venv/bin/python
.venv/bin/python -m unittest discover -s tests -v
```

Bootstrap verification passed all 53 existing tests and completed the five-cycle
mock run. The tests use fixtures and mocked token readers. No real
Schwab data or live authentication has been verified by these checks.

## Prepare live mode

Register the scanner with the shared helix-schwab-auth broker and set
`HELIX_AUTH_CREDENTIALS_FILE` in `.env`; see
[Schwab Authentication](../README.md#schwab-authentication). The scanner never
holds Schwab keys or refreshes tokens. Use
`SCANNER_MODE=live`, `DATA_DIR=data/live`, and the normal
`UOA_POLL_SECONDS=60`. Keep mock and live state in separate directories.
A blank Discord webhook leaves external notifications disabled.

Once configured, load `.env` and start the scanner with:

```sh
uv run --no-project --env-file .env -- .venv/bin/python -m app.main
```

Live mode stays running and waits while the market is closed. Stop it with Ctrl-C.
The pre-market/opening-report services are separate entry points and are not
started by this bootstrap.
