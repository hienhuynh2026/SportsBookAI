# sportsbetAI — Developer Documentation

Written for someone who did not build this codebase. It explains what each part
does, how data flows through the system, and how the machine learning works
(assuming no prior ML background).

| Doc | What it covers |
| --- | --- |
| [BACKEND.md](BACKEND.md) | FastAPI server, endpoints, polling loops, WebSockets, data sources |
| [FRONTEND.md](FRONTEND.md) | Next.js pages, how live data reaches the UI |
| [ML_TRAINING.md](ML_TRAINING.md) | How the models work and how to train them, from scratch |
| [WNBA_NOTES.md](WNBA_NOTES.md) | This was an NBA app; what the WNBA conversion changed and what's still outstanding |

---

## The one-paragraph version

The app shows live WNBA games with two kinds of predictions: **who will win**
(a live win probability that updates as the game goes) and **what each player
will finish with** (points, rebounds, assists). A Python backend polls ESPN
every few seconds for game state, runs saved machine learning models over that
state, and pushes results to the browser over a WebSocket. A Next.js frontend
renders it. A separate offline pipeline (`ml/`) trains models on historical
data — it never runs as part of the live app.

## The three pieces

```
┌──────────────┐   HTTP + WebSocket   ┌──────────────┐   HTTP    ┌──────────┐
│   frontend/  │ ◄─────────────────►  │   backend/   │ ◄───────► │   ESPN   │
│  Next.js UI  │                      │   FastAPI    │           │ nba_api  │
│  port 3000   │                      │   port 8000  │           └──────────┘
└──────────────┘                      └──────┬───────┘
                                             │ loads .joblib files
                                             ▼
                                      ┌──────────────┐
                                      │pred_models/  │  ◄── trained offline
                                      └──────────────┘
                                             ▲
                                             │ (currently a manual copy)
                                      ┌──────┴───────┐
                                      │     ml/      │  offline training
                                      │  train.py    │  run by hand
                                      └──────────────┘
```

**The key thing to understand up front:** `ml/` is *not* part of the running
app. It is a separate offline pipeline you run by hand when you want new
models. It writes `.joblib` files. The backend reads `.joblib` files. That is
the entire connection between them — and right now it is not even automatic.
See [ML_TRAINING.md](ML_TRAINING.md#the-two-model-families) for the catch.

## Directory map

```
sportsbetAI/
├── backend/              FastAPI server (the live app)
│   ├── main.py           entry point: endpoints + background loops
│   ├── util.py           ESPN fetching, win probability, game clock parsing
│   ├── database.py       Postgres access (optional for local dev)
│   ├── standings.py      standings helpers
│   ├── state.py          in-memory shared state between loops
│   ├── pred_models/      *** the models the live app actually uses ***
│   ├── services/
│   │   └── live_props/   player projection subsystem
│   ├── documents/        pre-existing API notes
│   └── tests/            pytest suite
│
├── frontend/             Next.js UI
│   └── src/app/          App Router pages and components
│
├── ml/                   offline training pipeline (NOT part of the app)
│   ├── config.py         all tunable settings
│   ├── data.py           downloads + caches historical data
│   ├── features.py       turns raw stats into model inputs
│   ├── models.py         model definitions
│   ├── train.py          the script you actually run
│   ├── data/             cached .parquet downloads
│   ├── models/           training output (.joblib)
│   └── reports/          calibration plots, EVAL.md
│
└── docs/                 you are here
```

## Running it

Two terminals. Backend must run from `backend/` — it imports `util`, `state`,
`database` as top-level modules, so any other working directory fails.

```bash
# terminal 1
cd backend && source venv/bin/activate && uvicorn main:app --reload   # :8000

# terminal 2
cd frontend && npm run dev                                            # :3000
```

Postgres is **not** required for local development. The connection is lazy, so
the server starts fine without it; only historical game pages and saved
probability timelines need it.

## Where to start reading

If you want to understand the live app, start at
[`backend/main.py`](../backend/main.py) — the `lifespan` function near the
bottom starts three background loops, and those loops drive everything.

If you want to understand the predictions, read
[ML_TRAINING.md](ML_TRAINING.md) first, then
[`backend/services/live_props/model_runner.py`](../backend/services/live_props/model_runner.py).
