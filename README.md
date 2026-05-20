# Polymarket Signal & Trading Bot

A production-oriented bot that monitors Polymarket markets (politics, geopolitics,
central-bank decisions, court/regulatory outcomes) to detect potentially informed
trading activity and mispriced opportunities, then alerts via WhatsApp or
auto-executes under a strict confidence threshold.

> **Status:** Phase 1 (scaffold, config, database, core math) is complete and
> tested. Collectors, signal detectors, notifications, execution, risk, and
> backtesting are wired incrementally — see the [roadmap](#roadmap).

> ⚠️ **Disclaimer.** Trading prediction markets is risky and may be restricted in
> your jurisdiction. This software is provided as-is for research/educational use.
> You are responsible for compliance, custody of keys, and any funds at risk.
> Start with `AUTO_EXECUTE_ENABLED=false` and the `KILL_SWITCH` available.

## Architecture

```
app/
├── config.py            # Pydantic-settings: typed, validated env config
├── logger.py            # Loguru console + rotating JSON file sinks
├── database.py          # Async SQLAlchemy engine + TimescaleDB bootstrap
├── models.py            # ORM models; trades & orderbook_snapshots = hypertables
├── schemas.py           # Pydantic contracts passed between modules
├── utils.py             # Time helpers + Kelly criterion
├── pipeline.py          # detectors -> score -> auto-exec / semi-auto branching
├── confirmation.py      # inbound replies + stale-quote protection
├── api.py               # FastAPI: health + Twilio inbound webhook
├── main.py              # CLI: run | init-db | config
│
├── collectors/          # markets (Gamma), trade ingest, orderbook ws, wallet stats
├── signals/             # whale, momentum, orderbook imbalance, smart-wallet,
│                        #   fair-value ensemble, opportunity scorer
├── execution/           # risk manager + circuit breakers, price client, executor, positions
├── notifications/       # WhatsApp notifier + command parser (+ stale-quote check)
└── backtesting/         # event-driven backtester (replay -> settle -> metrics)
```

### Opportunity score

Individual signal scores (each normalized to `[0, 1]`) are fused into one score:

```
score = 0.30*whale + 0.25*smart_wallet + 0.20*momentum
      + 0.15*orderbook + 0.10*fair_value
```

Weights live in config and are validated to sum to `1.0`. If
`score >= ALERT_SCORE_THRESHOLD` a WhatsApp alert is sent; if
`score >= AUTO_EXECUTE_THRESHOLD` and auto-execute is enabled, the trade is routed
straight to execution.

### Position sizing (Kelly)

For a binary market share priced at `c` with model fair probability `p`:

```
f* = (p - c) / (1 - c)
```

`RiskManager.kelly_size` applies a fractional-Kelly multiplier, then caps by
`MAX_PCT_CAPITAL_PER_TRADE` and (for auto-trades) `MAX_AUTO_EXECUTE_SIZE_USD`.

## Quick start

### 1. Configure

```bash
cp .env.example .env
# Edit .env — at minimum set DATABASE_URL. Wallet/Twilio keys only needed
# for execution and notifications respectively.
```

### 2. Run with Docker (recommended)

```bash
docker compose up -d timescaledb redis     # start datastores
docker compose up bot                       # init-db then run the supervisor
# optional monitoring dashboard / Twilio webhook receiver:
docker compose --profile dashboard up -d dashboard
```

### 3. Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

python -m app.main config      # print effective config (secrets redacted)
python -m app.main init-db     # create extension, tables, hypertables
python -m app.main run         # start the supervisor
python -m app.main backtest    # replay the last 30 days from the DB
```

## Testing

```bash
pip install -r requirements-dev.txt
pytest                 # unit tests (config, Kelly, scoring, parser, fair-value)
ruff check .           # lint
mypy app               # type-check
```

## Configuration reference

All settings are in [`.env.example`](.env.example) and validated in
[`app/config.py`](app/config.py). Highlights:

| Group | Keys |
|------|------|
| Auto-exec | `AUTO_EXECUTE_ENABLED`, `AUTO_EXECUTE_THRESHOLD`, `MAX_AUTO_EXECUTE_SIZE_USD` |
| Signals | `WHALE_NOTIONAL_USD`, `WHALE_SHARE_COUNT`, `MOMENTUM_*`, `ALERT_SCORE_THRESHOLD` |
| Weights | `WEIGHT_WHALE`, `WEIGHT_SMART_WALLET`, `WEIGHT_MOMENTUM`, `WEIGHT_ORDERBOOK`, `WEIGHT_FAIR_VALUE` |
| Risk | `BANKROLL_USD`, `MAX_PCT_CAPITAL_PER_TRADE`, `KELLY_FRACTION`, `MAX_DAILY_LOSS_USD`, `MAX_CONCURRENT_POSITIONS`, `SLIPPAGE_TOLERANCE` |
| Circuit breaker | `AUTO_EXECUTE_MAX_DAILY_LOSS_USD`, `AUTO_EXECUTE_MAX_TRADES_PER_DAY` |
| Safety | `KILL_SWITCH` |

## Monitoring

The optional FastAPI service (compose `dashboard` profile, or `uvicorn app.api:app`)
exposes:

- `GET /health` — liveness probe.
- `GET /status` — safety-relevant flags (auto-execute, kill switch, thresholds); no secrets.
- `POST /webhooks/twilio` — inbound WhatsApp replies (point your Twilio sandbox here).

## Operations runbook

- **Start safe.** Run with `AUTO_EXECUTE_ENABLED=false` first; watch the
  semi-automated WhatsApp alerts and the logs before enabling auto-execution.
- **Kill switch.** Set `KILL_SWITCH=true` and restart to halt all alerts and
  execution immediately. `decide()` and the executor both honor it.
- **Circuit breaker.** Auto-execution self-disables when the auto daily-loss limit
  (`AUTO_EXECUTE_MAX_DAILY_LOSS_USD`) or the trade-frequency cap
  (`AUTO_EXECUTE_MAX_TRADES_PER_DAY`) is breached; auto signals then fall back to
  manual alerts. Counters reset at UTC midnight.
- **Confirm a manual alert.** Reply `BUY <amt>`, `SELL <amt>`, or `IGNORE`. The
  live price is re-fetched and the trade is rejected if it has drifted beyond
  `SLIPPAGE_TOLERANCE` from the quoted price (stale-quote protection). Alerts
  older than `CONFIRMATION_EXPIRY_SEC` can no longer be confirmed.
- **Validate config** with `python -m app.main config` (secrets are redacted).

## Safety & limitations

- **Real money.** A misconfiguration can lose funds. Keep the trading wallet
  funded minimally, prefer fractional Kelly (`KELLY_FRACTION < 1`), and cap
  `MAX_AUTO_EXECUTE_SIZE_USD`.
- **The live order path is integration-tested only.** The web3 / py-clob-client
  calls are unit-tested with fakes; verify on a funded wallet with tiny sizes
  before trusting auto-execution.
- **The backtester models logic, not microstructure** — no order-book queue
  position or partial-fill modeling, so live results will differ from backtests.
- **Keys & compliance are yours.** Never commit `.env`. Confirm prediction-market
  trading is permitted in your jurisdiction.

## Roadmap

- [x] **Phase 1** — Scaffold, config, TimescaleDB models, Kelly + scoring + parser, tests
- [x] **Phase 2** — Market/trade/orderbook/wallet collectors
- [x] **Phase 3** — Signal detectors (dual-timeframe momentum, smart-wallet, fair value)
- [x] **Phase 4** — Twilio WhatsApp alerts + auto/semi branching
- [x] **Phase 5** — Confirmation parser + stale-quote protection
- [x] **Phase 6** — Execution (Polygon gas checks, slippage, retries, polling)
- [x] **Phase 7** — Risk circuit breakers + kill switch enforcement
- [x] **Phase 8** — Backtesting
- [x] **Phase 9** — Hardening + docs (Makefile, /status, runbook, safety notes)
