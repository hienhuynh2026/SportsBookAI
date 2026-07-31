# WNBA Conversion Notes

This codebase was originally an **NBA** app. It was converted to the WNBA as a
hard swap — NBA support was removed rather than kept behind a flag.

This file records what changed and, more importantly, **what is still
NBA-derived**, so nobody mistakes a leftover for intentional behavior.

---

## Why the WNBA is not a find-and-replace

Four things differ in ways that reach into the model inputs:

| | NBA | WNBA |
| --- | --- | --- |
| Regulation | 48 min (720s quarters) | **40 min (600s quarters)** |
| Season key | `"2025-26"` | `"2026"` (single year) |
| `nba_api` league id | `"00"` | `"10"` |
| ESPN team ids | `1610612xxx` | small ints (3, 5, 17…) + expansion ids |
| Teams | 30 | 15 |

The clock is the dangerous one. `seconds_remaining` is a **model input**, so
wrong constants don't crash anything — they just silently skew every
prediction. Those live in [`util.py`](../backend/util.py#L69).

---

## What changed

**Backend**

- All ESPN URLs → `/basketball/wnba/`
- `_SEC_PER_QUARTER` 720 → 600, `_SEC_TOTAL_REGULATION` 2880 → 2400, and a
  hardcoded `48 * 60` pregame default → `_SEC_TOTAL_REGULATION`
- `nba_api` calls pass `league_id="10"`
- `current_nba_season_key()` → `current_wnba_season_key()`, returning `"2026"`
- NBA team-ID map replaced with the 15 ESPN WNBA ids
- Removed a dead `leaguestandings` import that was never called

**Frontend**

- Logo and headshot CDN paths → `wnba`
- `resources/colors.tsx` rewritten with WNBA colors from ESPN's teams endpoint
- "NBA" copy → "WNBA" in title, description, and standings header

**ML**

- `config.py`: `LEAGUE_ID = "10"`, seasons `["2024","2025","2026"]`
- `league_id` threaded through all four `nba_api` calls in `data.py`
- Retrained on 14,617 WNBA player-games
- NBA parquet cache moved to `ml/data/nba_archive/`

---

## Two bugs found during the conversion

**1. The leakage assertion was wrong (not the features).**
`assert_no_leakage()` assumed row 2's rolling average equals row 1's stat. But
[`train.py:265`](../ml/train.py#L265) drops each player's first game (all-NaN
rolling features) *before* the check runs, so that can never hold. There was no
actual leakage. Rewritten to compare `rolling_pts_5[j]` against the mean of
`PTS[j-5:j]` at a position where the window is fully retained, across 5 players
instead of breaking after one. Verified with a negative control.

**2. ESPN's WNBA standings parser.**
[`util.py:939`](../backend/util.py#L939) read `abbreviation` first, which is
`"E"`/`"W"` for the WNBA, so `"east" in "e"` was false and the endpoint
returned a 500. Now prefers the full name (`"Eastern Conference"`).

Also: the WNBA logo path has **no `/scoreboard/`** segment. The NBA form
`/i/teamlogos/wnba/500/scoreboard/{ab}.png` 404s for most WNBA teams; the
correct form is `/i/teamlogos/wnba/500/{ab}.png` (verified 15/15).

---

## ⚠️ Still NBA-trained

**The live in-game props models and the win-probability model were not
retrained.** These are the ones the app actually serves:

- `backend/pred_models/pts_model.joblib`, `reb_model.joblib`, `ast_model.joblib`
- `backend/pred_models/wp_lr.joblib`

They are currently NBA-trained models being fed WNBA inputs. Output looks
plausible but should not be trusted — WNBA scoring scales and a 40-minute game
are not what they learned.

Retraining them is **not** `ml/train.py`. That script trains the *pregame*
models, which have a different feature contract entirely — see
[ML_TRAINING.md](ML_TRAINING.md#part-2-this-projects-two-model-families).
The live models come from the play-by-play pipeline:
`ml/preprocessing/scrape_pts.py`, `scrape_wp.py`, and the `ml/models_*/` and
`ml/wp_models/` notebooks.

Feasibility is confirmed: WNBA play-by-play returns fine from `nba_api`
(`playbyplayv2`, ~400 rows/game, 209 games in 2026). It's a scrape across three
seasons, not a config change.

`ml/preprocessing/scrape_pts.py` already had its `SEC_PER_QUARTER` updated to
600, so that part is ready.

---

## Other known gaps

- **No playoff evaluation.** The 2026 WNBA playoffs haven't started, so the
  temporal holdout contains zero playoff games. Training warns about this.
- **2 failing backend tests**, pre-existing and unrelated:
  `sanitize_prediction` rounds to 1 decimal, tests expect 2.
- **Logo images** in `frontend/public/` still read "Sports Betting" and are
  NBA-era artwork.
- **`db name`** is still `sports_betting`; renaming needs a matching database
  rename.
