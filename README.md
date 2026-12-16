# Crypto Futures Trading Research Platform

An event-driven platform for algorithmic trading on Binance Futures (USDT-M), built to answer one question first: does the strategy have a measurable edge?

> **TL;DR**
> - **What:** 8 Python microservices on k3s (scanner, news filter, selector, executor, outcome tracker, API, Telegram, market data), RabbitMQ, PostgreSQL, Redis, Prometheus + Grafana.
> - **How:** a replay engine runs the live scanner code over historical data. Each experiment has a hypothesis written before the run, a random-direction control and a fixed readiness criterion.
> - **Result:** no statistical edge. Fees ate **0.23 R per trade** and signal `confidence` did not predict outcomes. Over 32 months the main setup averaged **−0.007 R per trade** after fees and slippage, which is zero within noise. The project stopped before risking real capital.

*Research project. Not financial advice. Real trading (`DRY_RUN=false`) was never turned on.*

## Why

Most retail trading bots are judged by a good-looking backtest. I wanted a pipeline that would tell me honestly if a strategy works *before* real money is at risk. The same pipeline also produces a labelled dataset for fine-tuning a decision model in a sibling project.

## Architecture

```mermaid
flowchart LR
    BIN["Binance Futures API"] --> WS["websocket-service"]
    WS --> REDIS[("Redis")]
    BIN --> SG["signal-generator"]
    SG -->|"signal.raw"| NF["news-filter"]
    NF -->|"signal.scored"| SEL["selector"]
    SEL -->|"signal.selected"| OE["order-executor"]
    OE -->|"orders, DRY_RUN"| BIN
    OE -->|"trade.executed"| ST["signal-tracker"]
    SG --> PG[("PostgreSQL")]
    ST --> PG
    API["api-gateway"] --> PG
    TG["telegram-bot"] --> API
    API -->|"JSONL dataset"| NT["nimble-training repo"]
    PROM["Prometheus + Grafana"] -.->|"scrape"| SG
```

Services talk through RabbitMQ events (Pydantic schemas in `shared/`). Labelled arrows between services are RabbitMQ topics. Prometheus scrapes every service.

- **signal-generator** – scans the top USDT perpetuals, scores technical setups, renders a feature "card" per signal. Also hosts the replay engine.
- **news-filter** – adds news features to each signal; asks a local decision model for probabilities and falls back to a bypass if the model is down.
- **selector** – decides which signals to trade. Currently a stub (takes all except news-blocked); designed for a trained model later.
- **order-executor** – portfolio risk manager (position limits, correlation, drawdown kill switch) and position management.
- **signal-tracker** – labels every signal, traded or not, with its outcome in R-multiples.
- **api-gateway** – FastAPI REST API, backtests and the dataset export endpoint.
- **telegram-bot** – notifications and control commands (`/pause`, `/resume`, `/close`). No human approves trades.
- **websocket-service** – real-time Binance prices into Redis.

## Research method

- **Hypothesis first.** Each experiment is a JSON config (`experiments/`). The hypothesis, the expected numbers and the rejection rule go into the journal *before* the run (see the git history).
- **One change per experiment** on top of the previous config.
- **Replay** uses the same scanner code as live trading, with no future data. Data comes from public Binance archives. Universe: top-50 perpetuals by volume, chosen each month, including later-delisted coins.
- **Paired control:** the same entry points with a random direction. An edge must beat the coin flip, not just be positive.
- **Statistics by month:** months are treated as blocks, and each criterion needs t ≥ 2.0.
- **Held-out months** (2026-09 and 2026-10) are hidden by the analysis script. They were never opened, because no config passed.
- **Readiness criterion** before any model training: a simple model on card features reaches AUC ≥ 0.56 on a test period of at least 6 months, and its top 20% of trades have positive net R.

| ID | One change | Result (R per trade, after fees) |
|---|---|---|
| E00 | Baseline: 15m, tight stop, partial take-profits | −0.281 net; fees 0.23 R; AUC 0.516 |
| E01–E03 | Wider stop, no partials, limit entry + maker exit | Fees 0.214 → 0.032 R |
| E04 | 1h timeframe, 24 h horizon | +0.047 net incl. slippage (8 months, 2026) |
| E05 | Control for E04: random direction | E04 beat it in only 4 of 8 months; gains followed market direction |
| E06 / E07 | Regime filters / 20-day trend filter | Both rejected |
| E08 | E04 vs control over 32 months (2024-01 to 2026-08) | Net −0.007 (t = −0.40); edge over control +0.026, t = 1.44 < 2.0 |
| E09 / E10 | Re-test E06 / E07 over 32 months | Rejected / not proven (t = −0.39 / 0.88) |

Full journal (Russian, with monthly tables): [`docs/research/experiments.md`](docs/research/experiments.md).

## Key design decisions

| Decision | Why | Trade-off |
|---|---|---|
| Replay runs the live scanner code | Backtest and production cannot drift apart | Slower than a vectorised backtest (~1 h 15 min per 10-month run) |
| Label every signal, not only traded ones | Unbiased training data and outcome stats | More storage and labelling work |
| Random-direction paired control | Separates real edge from market drift | Doubles the compute for each experiment |
| Fixed readiness gate before ML training | Training on noise gives a model that only looks good | The model project waits, possibly forever |
| Models return probabilities, never text, in the trade path | Deterministic, testable decisions | Less "explainable" than LLM commentary |
| One environment, `DRY_RUN` by default | Simple ops for a one-person project | No staging; safety depends on config and the risk manager |

## Results

- **Phase 2 data review** (37,576 replayed signals, 174 symbols, 10 months): average R **−0.054 before fees, −0.281 after**. Fees averaged **0.227 R** per trade because the median stop was only 0.76% of price.
- **Confidence did not predict outcomes:** net R was between −0.083 and −0.004 in every bucket from ≤80 to >95, with no trend. A logistic regression on all card features reached **AUC 0.516**.
- **Replay matched live:** one live day (41 signals, −0.24 R) agreed with replay.
- **Trade economics fixed, edge not found:** fees dropped from 0.214 to 0.032 R per trade (E00b → E03). Over 32 months (27,657 trades, 340 symbols), the best config was not different from zero, and the readiness AUC stayed at 0.514–0.516 against the 0.56 bar.
- **Data quality:** a price-rounding bug for sub-cent coins was found, measured (about 0.004 R impact on E04) and documented in the journal, not hidden.
- 185 pytest tests (SQLite, no external services).

## Tech stack

Python 3.12 · FastAPI · RabbitMQ (aio-pika) · PostgreSQL (SQLAlchemy, Alembic) · Redis · pandas / NumPy / SciPy · Docker · k3s + Helm · Prometheus + Grafana (5 dashboards) · python-telegram-bot

## Quick start

```bash
cp .env.example .env            # fill in your own keys; keep DRY_RUN=true
docker compose up -d --build    # Postgres, Redis, RabbitMQ, migrations, all 8 services

# tests
pip install -e shared pytest jsonschema pyarrow fastapi uvicorn httpx pandas numpy pandas-ta scipy apscheduler python-telegram-bot matplotlib
python -m pytest tests -q

# one experiment: replay + evaluation
python -m signal_generator.replay run --from 2026-01-01 --to 2026-08-31 \
  --config experiments/E04.json --workers 2 --run-id E04-v1
python -I scripts/analysis/readiness.py --run-id E04-v1
```

Kubernetes: Helm chart in `helm/trading-platform`, build and deploy script in `scripts/build_and_import.sh`. More detail in [`docs/development.md`](docs/development.md) (Russian).

## Related

- [nimble-training](https://github.com/devbatyr/nimble-training) fine-tunes a decision model on the dataset exported here. The boundary between the two repos is the [dataset contract](docs/training/dataset-contract.md) (v1.2): JSONL cards, outcome labels incl. fees, and `group_id` for leak-free splits.

## How it was built

Spec-driven, multi-agent AI workflow: an architect agent writes the roadmap and acceptance criteria, a lead agent turns each phase into tasks and reviews the commits, an executor agent implements and tests. I set the direction, read each phase report and decided whether to continue ([`docs/WORKFLOW.md`](docs/WORKFLOW.md), Russian).

## Status & what I'd do differently

- **Stopped at Phase 3 (edge research) after E10.** The roadmap condition "no entry edge on 1h" was met, so there was no live trading and no model training on this data.
- **Validate the edge before building the platform.** The replay engine and the paired control should have come first; most of the microservices were built before I knew there was anything to trade.
- **Start with longer history.** Eight months could not separate a +0.05 R effect from ±0.15 R monthly noise. I should have used the 32-month window from day one.
- **Next step, if continued:** a different strategy family (medium-term trend on 4h/1d, picking assets rather than entries), as listed in the roadmap.

---

Russian version of the original README: [`docs/README.ru.md`](docs/README.ru.md) · Roadmap: [`ROADMAP.md`](ROADMAP.md) (Russian)
