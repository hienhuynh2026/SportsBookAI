# ML Player Prop Model Audit

Audited on: 2026-05-13

## Summary

The repo contains two model families:

1. **Win probability models** (`ml/wp_models/`, `ml/xgboost.ipynb`) -- predict whether the
   home team wins an NBA game given in-game state. Not the focus of this rebuild.
2. **Player prop models** (`ml/models_AST/`, `ml/preprocessing/scrape_pts.py`,
   `backend/services/live_props/`) -- predict how many more points/rebounds/assists a player
   will accumulate in the remainder of a game. **This is what we are replacing.**

The prop models are fundamentally misaligned with the goal of predicting
P(player exceeds a betting line). Every major design decision needs to change.

---

## File-by-File Audit

### 1. `ml/preprocessing/scrape_pts.py`

**Purpose**: Scrape play-by-play data from the NBA CDN for 4 seasons (2021-22 through
2024-25). For each play where a tracked player scores, rebounds, or assists, emit a row
with in-game state and final stat totals.

**Data source**: `nba_api.stats.endpoints.leaguegamefinder` for game lists,
`cdn.nba.com/static/json/liveData/playbyplay/` for play-by-play.

**Date range**: 2021-22, 2022-23, 2023-24, 2024-25 regular seasons.

**Critical problem**: Only pulls `season_type_nullable="Regular Season"`. No playoff
games are scraped at all.

**Output**: `ml/datasets/props_training.csv` (not checked in; must be regenerated).

**Columns produced**:
- game_id, player_id, season
- seconds_remaining, current_points, current_minutes, season_ppg, season_fga,
  season_mpg, fga_so_far, 3pa_so_far, season_3pa, current_rebounds, season_rebounds,
  current_assists, season_assists, score_differential
- final_points, final_rebounds, final_assists

---

### 2. `ml/models_AST/xgboost.ipynb` (Assists model)

| Item | Finding |
|------|---------|
| **Target variable** | `assists_remaining = final_assists - current_assists` (regression) |
| **Features** | seconds_remaining, current_minutes, season_mpg, current_assists, season_assists, score_differential |
| **Train/test split** | `train_test_split(test_size=0.3, random_state=42)` -- **random, not temporal** |
| **Model class** | `XGBRegressor(n_estimators=500, max_depth=7, learning_rate=0.1, subsample=0.9)` |
| **Evaluation metric** | MAE, RMSE, R^2 |
| **Calibration** | None |
| **P(over line) computation** | None. Model outputs a point estimate of remaining assists. |
| **Leakage** | See leakage section below. |
| **Playoff awareness** | None. Training data is regular season only. |

---

### 3. `ml/models_AST/grid_search_ast.py`

Same approach as the notebook but with a grid search over hyperparameters. Same features,
same random split, same leakage issues.

---

### 4. `ml/wp_models/lr.ipynb`, `random_forest.ipynb`, `nn.ipynb`, `xgboost.ipynb`

These are **win probability** models, not player prop models. They predict HOME_WIN
(binary) from in-game state. Separate concern from this rebuild. Key observations:

- Target: HOME_WIN (binary)
- Features: SECONDS_REMAINING, HOME_SCORE, AWAY_SCORE, team records, L10 records
- Split: random (not temporal)
- Data: regular season only
- Served from `backend/util.py` via `backend/pred_models/wp_lr.joblib`

---

### 5. `backend/services/live_props/model_runner.py`

Loads `pts_model.joblib`, `reb_model.joblib`, `ast_model.joblib` from
`backend/pred_models/`. Calls `model.predict(x)[0]` to get a single float
(predicted remaining stat), then `service.py` adds it to the current stat total.

This is a **live in-game projection** pipeline: "given that the player has 12 points
with 8 minutes left, they will score approximately 5 more." Not a pre-game prop
probability.

---

### 6. `backend/services/live_props/features.py`

Builds the feature vector for the live prop models from ESPN boxscore data. Features
are the same columns as the training notebooks: seconds_remaining, current_points,
current_minutes, season stats, score_differential, etc.

---

### 7. `backend/services/live_props/service.py`

Orchestrates live prop computation. For each game, it fetches ESPN lineups and boxscore
data, builds features, calls `predict_remaining()` for pts/reb/ast, and adds the
prediction to the current stat total to produce a "projected final" stat line.

---

### 8. `backend/services/live_props/season_stats.py`

Fetches season averages per player from ESPN and `nba_api.LeagueDashPlayerStats`. Caches
results daily. These are **full-season** averages (not computed excluding the target game).

---

## Leakage Analysis

### Confirmed Leakage

1. **Season averages include future games**: `scrape_pts.py` calls
   `LeagueDashPlayerStats(season=season)` once per season and uses those stats for all
   games in that season. A game played in November uses the player's season averages
   computed over the entire season, including games in December through April. The backend
   serving path (`season_stats.py`) has the same issue -- it calls `LeagueDashPlayerStats`
   for the current season and uses the result for all players regardless of game date.

2. **In-game state as feature for pre-game prediction**: The existing model requires
   `current_points`, `current_minutes`, `seconds_remaining`, `fga_so_far`, etc. These are
   only available during a live game. If you want to predict a prop **before** the game
   starts, these features are all zero, and the model has never trained on that regime.

3. **Same-game contamination via random split**: With random train/test splitting,
   multiple rows from the same game (each captured at different in-game moments) can land
   in both train and test sets. The model has seen partial trajectories of the same game
   performance.

4. **Target leakage via score_differential**: The score differential at a given moment in
   the game is correlated with the player's own scoring contribution (i.e., if a player
   has scored a lot, their team's score is higher). This creates a feedback loop.

### Not Leakage but Still Problematic

5. **No opponent strength features**: Defensive rating, pace, and position-specific
   defense are absent. The model cannot distinguish between facing the best and worst
   defense in the league.

6. **No home/away feature**: Missing entirely.

7. **No rest/back-to-back feature**: Missing entirely.

---

## Fundamental Design Problems

### Problem 1: Wrong prediction target

The existing models predict "remaining stat from current game state." This is designed for
live in-game projections (e.g., updating a projection as the game progresses). For
**pre-game** prop betting, we need P(player exceeds line X), which requires:

- A model that predicts the **distribution** of the final stat (not a point estimate).
- The ability to compute P(stat > line) from that distribution.
- Features that are available **before** the game starts.

### Problem 2: No playoff awareness

- Training data is regular season only.
- No `is_playoffs` flag.
- No weighting to account for playoff regime shifts (reduced minutes for role players,
  increased usage for stars, slower pace, higher defensive intensity).

### Problem 3: No calibration

The models output a single regression prediction. There is no:
- Probability calibration.
- Uncertainty estimation.
- Distribution fitting.
- Way to compute P(over) vs P(under) at a given line.

### Problem 4: No temporal awareness in evaluation

Random splits mean evaluation metrics are inflated by same-game leakage and
future-data leakage. True out-of-sample performance is unknown.

---

## Existing Data Usability

The `ml/datasets/` directory is empty (not checked in). The CSV must be regenerated
by running `scrape_pts.py`. Even if regenerated:

- It only contains regular season data.
- It contains play-by-play snapshots (one row per event), not one row per player-game.
- Season averages are computed over the full season, not up to game date.
- It lacks opponent stats, home/away, rest days, and playoff flags.

**Verdict**: The existing data pipeline is unusable for the new model. We need a fresh
data pull using `nba_api` that produces one row per player-game with leakage-free
features.

### nba_api endpoints for the rebuild

| Endpoint | Purpose |
|----------|---------|
| `playergamelog.PlayerGameLog` | Per-player, per-game box score stats (pts, reb, ast, min, FG/3P/FT attempts) |
| `leaguegamefinder.LeagueGameFinder` | List all games in a season (regular + playoffs) with team IDs, dates |
| `teamgamelog.TeamGameLog` | Per-team, per-game stats (pace, OFFRTG, DEFRTG via advanced) |
| `leaguedashteamstats.LeagueDashTeamStats` | Team-level season stats for defensive rating lookups |
| `leaguedashplayerstats.LeagueDashPlayerStats` | Season totals (for building cumulative averages up to each game) |

---

## Existing Backend Integration

The backend loads prop models from `backend/pred_models/{pts,reb,ast}_model.joblib`.
The serving code in `backend/services/live_props/model_runner.py` calls
`model.predict(x)[0]` and expects a float (predicted remaining stat).

After the rebuild, we will either:
- Replace the `.joblib` files and adapt the serving code to call the new
  `ml/predict.py:predict_prob()` function, or
- Keep the old serving path as-is for the live in-game projections (they serve a
  different use case) and add the new pre-game prop probability model alongside it.

The win probability model (`backend/pred_models/wp_lr.joblib`, loaded by
`backend/util.py`) is unrelated to the prop rebuild and will not be modified.

---

## Live-State Features That Must Be Removed

The following features used in the existing prop models require the game to have started.
They are not available at tipoff and must NOT be carried forward into the rebuild.

| Feature | Why it is live-only |
|---------|---------------------|
| `seconds_remaining` | Requires knowing what period/clock the game is at |
| `current_points` | Points the player has scored so far in this game |
| `current_rebounds` | Rebounds the player has grabbed so far in this game |
| `current_assists` | Assists the player has recorded so far in this game |
| `current_minutes` | Minutes the player has played so far in this game |
| `fga_so_far` | Field goal attempts the player has taken in this game |
| `3pa_so_far` | Three-point attempts the player has taken in this game |
| `score_differential` | Live game score difference (home - away) |
| `final_points` | Post-game stat used to compute target; not a feature but present in the data pipeline |
| `final_rebounds` | Same as above |
| `final_assists` | Same as above |

Every one of these features requires the game to be in progress or completed. A pregame
prediction model must use zero of them.

Additionally, `season_ppg`, `season_fga`, `season_mpg`, `season_3pa`, `season_rebounds`,
and `season_assists` as currently computed are **leaked** because they use full-season
totals from `LeagueDashPlayerStats`, which includes games after the target game date.
These must be recomputed as rolling or cumulative averages using only games strictly
before the target game.

---

## Conclusion

Every layer of the existing prop pipeline needs to be rebuilt:

| Layer | Current State | Required State |
|-------|---------------|----------------|
| Data | Regular season PBP snapshots with season-wide averages | Player-game rows with leakage-free rolling features, both regular season and playoffs |
| Target | Regression on remaining stat from in-game state | Distribution over final stat (Normal for pts/reb/ast, Poisson for stl/blk/3pm) |
| Features | 6 in-game + season-wide features, no opponent/context | 15+ pre-game features with rolling windows, opponent strength, playoff flags |
| Split | Random | Strictly temporal with walk-forward CV |
| Calibration | None | Isotonic calibration with reliability diagrams |
| Evaluation | MAE/RMSE/R^2 on contaminated test set | Log loss, Brier score, ROI on temporal holdout with playoff-specific breakdowns |
| Playoff handling | None | is_playoffs feature, time-decay weighting, playoff weight multiplier |
| Output | Single float (remaining stat) | P(over line), P(under line) with configurable line |
