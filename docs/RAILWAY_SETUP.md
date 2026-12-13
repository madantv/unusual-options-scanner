# Railway Setup

> **Live scanning no longer runs on Railway.** Schwab tokens now come from the
> shared helix-schwab-auth broker, which listens on loopback only, so the live
> scanner must run on the broker's machine (see
> [Schwab Authentication](../README.md#schwab-authentication)). The pre-market
> brief cron services below need no Schwab access and still work on Railway.

Previous scanner setup, kept for reference. Configure the existing scanner service's Railway start command as:

```bash
python -m app.main
```

Required Railway variables:

```text
DISCORD_UNUSUAL_OPTIONS_WEBHOOK=
SCANNER_MODE=live
SCANNER_TIMEZONE=America/New_York
DATA_DIR=/app/data
LOG_LEVEL=INFO
```

Optional tuning variables are listed in `.env.example`.

Runtime state is stored under `data/`:

```text
data/alert_state.json
```

Those JSON files are ignored by git.

## Separate Pre-Market Brief Cron Service

Create two services from this same GitHub repository. Configure the premarket
service to run `python -m app.premarket --report premarket` on
`45 12,13 * * 1-5`. Configure the opening-watch service to run
`python -m app.premarket --report opening` on `55 13,14 * * 1-5`. Set both
restart policies to `Never`. The application checks Eastern time and exits
without sending on the extra daylight-saving-time run.

Required variables for only this service:

```text
OPENAI_API_KEY=
DISCORD_PREMARKET_WEBHOOK=
PREMARKET_TIMEZONE=America/New_York
```

The Discord variable may use the same webhook as the options scanner. Keep the
OpenAI key in Railway variables and never commit it to the repository.
