# Backend

FastAPI (Python 3.13). Entry point: [`backend/main.py`](../backend/main.py).

Run from inside `backend/` — the code uses top-level imports (`from util import
...`), so a different working directory raises `ModuleNotFoundError`.

```bash
cd backend && source venv/bin/activate && uvicorn main:app --reload
```

---

## The mental model

The backend is a **polling loop with a cache**, not a request-driven API.

Three background tasks start when the server boots and run forever. They fetch
from ESPN, compute predictions, store results in memory, and push them to any
connected browsers. The REST endpoints mostly just hand back whatever those
loops last computed.

So when you see a number in the UI, it did not come from your page request. It
came from a loop that ran a moment ago.

### The three loops

Started in `lifespan()` at [main.py:284](../backend/main.py#L284):

| Loop | Interval | Job |
| --- | --- | --- |
| `poll_loop` | 5s | Fetch all games, compute win probabilities, broadcast to `games` topic, save finished games to Postgres |
| `detailed_poll_loop` | 5s | Fetch full box-score detail **only for games someone is watching**, broadcast to `game:{id}` |
| `props_poll_loop` | 30s | Compute live player projections, broadcast to `props` |

`detailed_poll_loop` is the interesting one: it calls `get_subscribed_game_ids()`,
which reads the WebSocket topic list and returns only the games with a live
subscriber. Nobody watching a game → no detail fetched for it. This is the main
thing keeping ESPN request volume down.

`lifespan` also cancels all three on shutdown, which is why Ctrl-C is clean.

---

## HTTP endpoints

All in [`main.py`](../backend/main.py).

| Method | Path | Returns |
| --- | --- | --- |
| GET | `/` | Liveness string |
| GET | `/health` | Health check |
| GET | `/api/games` | Today's games with scores, records, win probabilities |
| GET | `/api/games/{date}` | Games for a specific date (`YYYYMMDD`) |
| GET | `/api/games/history` | Completed games from Postgres |
| GET | `/api/games/stats/{game_id}` | Full box score for one game |
| GET | `/api/standings` | East/West standings with L10 and streaks |
| GET | `/api/props` | Live player projections |
| GET | `/api/props/odds/{player_name}` | Sportsbook odds (needs `ODDS_API_KEY`) |
| GET | `/api/v1/lineups/{game_date}` | Projected starting lineups |
| WS | `/ws` | Live push channel |

Route order matters: `/api/games/history` is declared *after* `/api/games/{date}`,
so `{date}` could shadow it. It currently works because of how FastAPI matches,
but be careful adding routes under `/api/games/`.

### A `/api/games` entry

```json
{
  "game_id": "401857099",
  "status": "End of 3rd",
  "home_team": "Tempo", "home_city": "Toronto", "home_abbreviation": "TOR",
  "home_wins": 10, "home_losses": 17, "home_score": 55,
  "away_team": "Lynx", "away_city": "Minnesota", "away_abbreviation": "MIN",
  "away_wins": 23, "away_losses": 6, "away_score": 81,
  "home_win_prob": 1.55, "away_win_prob": 98.44
}
```

Probabilities are **percentages (0–100)**, not fractions. The field is
`home_win_prob`, not `home_win_probability`.

---

## WebSockets

One endpoint, `/ws`, with a topic subscription system — a mini pub/sub. Managed
by `ConnectionManager` at [main.py:199](../backend/main.py#L199).

Topics:

- `games` — all games. **Auto-subscribed on connect**, so a client that just
  opens the socket and listens still gets the dashboard feed.
- `game:{id}` — detailed stats for one game. Subscribing here is what makes
  `detailed_poll_loop` start fetching that game.
- `props` — player projections.

Client messages are JSON:

```json
{"action": "subscribe",   "topic": "game:401857099"}
{"action": "unsubscribe", "topic": "game:401857099"}
```

Non-JSON text is ignored, so heartbeat pings are harmless. `broadcast_to_topic`
collects sockets that error on send and disconnects them, so dead connections
clean themselves up.

---

## Where the data comes from

Three external sources. None require credentials except the odds API.

**1. ESPN public API** — the main source. No key needed.

| Purpose | URL |
| --- | --- |
| Scoreboard | `site.api.espn.com/apis/site/v2/sports/basketball/wnba/scoreboard` |
| Game detail | `.../wnba/summary?event={id}` |
| Standings | `site.api.espn.com/apis/v2/sports/basketball/wnba/standings` |
| Rosters | `.../wnba/teams/{id}/roster` |
| Player stats | `.../wnba/athletes/{id}/splits`, `/gamelog`, `/stats` |

**2. `nba_api`** — a Python wrapper over stats.nba.com. Despite the name it
serves WNBA data when you pass `league_id="10"` (`"00"` is the NBA). Used in
[`season_stats.py`](../backend/services/live_props/season_stats.py) for
season averages. Note WNBA seasons are a single year (`"2026"`), not the NBA's
`"2025-26"`.

**3. sportsgameodds.com** — optional sportsbook lines. Needs `ODDS_API_KEY`.
Everything else works without it.

---

## Win probability

Lives in [`util.py`](../backend/util.py), not in `services/`.

Flow: `compute_win_probabilities()` → `calculate()` → `_load_wp_model()`.

The model is `pred_models/wp_lr.joblib` (logistic regression), loaded once and
cached. It takes 9 features:

```
SECONDS_REMAINING, HOME_SCORE, AWAY_SCORE,
HOME_WINS, HOME_LOSSES, AWAY_WINS, AWAY_LOSSES,
HOME_L10_WINS, AWAY_L10_WINS
```

Three shortcuts bypass the model entirely:

- Game is final → 100/0 for the winner
- Game hasn't started → scores zeroed, clock set to full regulation
- Model file missing → flat 50/50

`SECONDS_REMAINING` comes from `parse_status()`, which parses ESPN's status
strings (`"7:07 - 3rd"`, `"Halftime"`, `"End of 2nd"`) into seconds left in the
whole game. It is built on these constants:

```python
_SEC_PER_QUARTER      = 600   # WNBA: 10-minute quarters
_SEC_TOTAL_REGULATION = 2400  # 40 minutes
_SEC_OT               = 300   # 5-minute overtime
```

If you ever port this to another league, those three numbers are the first
thing to change — they feed a model input, so getting them wrong silently
skews every prediction rather than throwing an error.

---

## Live player props

Subsystem under [`services/live_props/`](../backend/services/live_props/).

| File | Role |
| --- | --- |
| `service.py` | Orchestrates: fetch lineups → per game, fetch summary → per player, build features → predict |
| `features.py` | Builds the 10 in-game features from an ESPN box score |
| `model_runner.py` | Loads and runs `pts/reb/ast_model.joblib` |
| `season_stats.py` | Season averages (ESPN, with `nba_api` fallback), cached daily |
| `poller.py` | The 30s loop |
| `broadcast.py` | Pushes snapshots to the `props` topic |
| `store.py` | In-memory last-known snapshot |
| `blowout.py` | Adjusts for garbage-time minutes |

The models predict **remaining** production, not the final total. `service.py`
adds what the player already has:

```python
projected_pts = current_points + predicted_remaining_points
```

The 10 features (`model_runner.py`, `FEATURE_COLUMNS`):

```
seconds_remaining, current_points, current_minutes,
season_ppg, season_fga, season_mpg,
fga_so_far, 3pa_so_far, season_3pa, score_differential
```

### Two failure modes that are silent

Worth knowing because neither produces an error in the UI:

1. **Missing or unloadable model file.** `_load_model()` catches every
   exception, prints to the server log, caches `None`, and
   `predict_remaining()` returns `0.0`. A projection of exactly `0.0` for
   everyone usually means the model didn't load — check the server output.

2. **Feature schema drift.** `FEATURE_COLUMNS` is maintained by hand and
   commented "based on the current model training notebooks." If the model was
   trained on a different column set, `_validate_model_schema()` prints a
   warning but still runs — and it only compares *counts*, so a reordered
   column list passes the check while producing nonsense.

---

## Database

[`database.py`](../backend/database.py). PostgreSQL via `psycopg2`. Optional
locally.

Config precedence: `DATABASE_URL` (Render-style, parsed into parts) →
otherwise `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` / `DB_PASSWORD`.

Connections are created per call in `get_db_connection()`, so nothing touches
Postgres until a DB-backed endpoint is hit. That's why the server boots fine
without it.

Used for: completed game archives and persisted win-probability timelines
(the graph on a finished game's page). Schema: `backend/sports-betting-db.sql`.

---

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | Comma-separated allowed origins |
| `CORS_ORIGIN_REGEX` | unset | Regex for preview deployments |
| `DATABASE_URL` | unset | Postgres connection string |
| `ODDS_API_KEY` | unset | Sportsbook odds |

`CORS_ORIGINS` must be set in production or the deployed frontend gets blocked
by the browser — the default only covers localhost.

---

## Tests

```bash
cd backend && ./venv/bin/python -m pytest tests/ -q
```

Must run in the venv: the code needs Python 3.13 (`datetime.UTC`) and
`psycopg2`. Note **2 tests currently fail** and did so before the WNBA work —
`sanitize_prediction` rounds to 1 decimal while the tests expect 2
(`12.3 != 12.35`). Stale assertions, not a live bug.
