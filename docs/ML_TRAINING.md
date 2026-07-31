# Machine Learning & Training

Written assuming no ML background. It covers the concepts as they appear in
this codebase, so you can read the code afterward and recognize what you're
looking at.

---

## Part 1: The concepts

### What a model actually is

A model is a file. In this project, a `.joblib` file.

Training is the process of reading historical data and writing that file.
Prediction is loading it and calling `.predict()`. That's the whole lifecycle.
Nothing about the live app is "learning" — the models are frozen the moment
training ends, and they stay frozen until you run training again and overwrite
the file.

### Features and labels

- **Feature** — an input. "This player averaged 18.2 points over her last 5
  games." Features are the columns you give the model.
- **Label** (or target) — the answer you want. "She scored 22 in this game."

Training shows the model thousands of (features → label) pairs and it learns
the mapping. This project's pregame model uses **51 features** per row; see
`get_feature_columns()` in [`features.py`](../ml/features.py#L320).

### The cardinal sin: data leakage

Leakage is when a feature secretly contains information from the thing you're
predicting. It's the most common way to build a model that looks brilliant in
testing and is useless in production.

Concrete example from this codebase: to predict tonight's points, a "recent
scoring average" feature is useful. But if that average *includes tonight's
game*, the model can partly read the answer off its own input. It'll score 95%
in testing and fail live, because on a real game night tonight's number does
not exist yet.

The fix is `shift(1)` — every rolling average is shifted to exclude the current
row:

```python
g[col_name] = g[stat].shift(1).rolling(w, min_periods=1).mean()
```

`assert_no_leakage()` in [`features.py`](../ml/features.py#L347) verifies this
on real data every run and aborts training if it fails. Do not delete or weaken
that check. It exists because this bug is invisible — leaked models don't
crash, they just quietly lie.

### Train/test split, and why this one is by date

You must evaluate on data the model never trained on, otherwise you're just
measuring memorization.

Most tutorials split randomly. **This project splits by time** — the most
recent 15% of games are the test set
(`temporal_train_test_split`, [`train.py`](../ml/train.py#L72)).

That's deliberate, and it matters. A random split would put a game from June in
training and a game from May in testing — the model would effectively know the
future when predicting the past. A temporal split mimics reality: learn from
everything up to a date, predict what comes after.

The trade-off is that the test set is whatever happened to occur most recently.
Right now that's a warning you'll see in the logs:

```
WARNING: No playoff games in holdout. Evaluation will not cover the playoff regime.
```

The 2026 WNBA playoffs haven't happened yet, so playoff accuracy is currently
unmeasured. That is a real gap in what the metrics tell you.

### Sample weights

Not every training row deserves equal say. Two adjustments in
`compute_sample_weights()` ([`train.py`](../ml/train.py#L44)):

**Time decay** — old games matter less. Rosters change, players develop.

```python
weight = 0.5 ** (days_since_game / HALF_LIFE_DAYS)     # HALF_LIFE_DAYS = 180
```

A half-life of 180 days means a game from 6 months ago counts half as much as
today's, one from a year ago a quarter as much. This is a knob worth tuning:
the WNBA season is ~4 months, so 180 days spans roughly one full season.

**Playoff boost** — playoff games get multiplied by
`PLAYOFF_WEIGHT_MULTIPLIER` (1.75) when predicting playoffs, since playoff
basketball has different rotations and intensity.

### Predicting a distribution, not a number

This is the most interesting design choice here, and it's why the models are
built the way they are.

For betting you don't want "she'll score 18.4." You want "what's the chance she
goes over 17.5?" That requires knowing the *spread* of likely outcomes, not
just the center. A player who reliably scores 18±2 and one who swings 18±9 have
the same average and completely different over/under odds.

So each model outputs a probability distribution. Two kinds:

**`NormalStatModel`** — for PTS, REB, AST ([`models.py`](../ml/models.py#L23)).
It trains **two** XGBoost regressors:

1. `mean_model` predicts the expected value.
2. `var_model` predicts the *variance* — trained on the squared errors of the
   first model. It literally learns "how wrong is the mean model usually, for a
   player like this?"

Then the over probability comes from the normal distribution:

```
P(over line) = 1 - Φ((line + 0.5 - mean) / std)
```

The `+ 0.5` is a continuity correction: real stats are whole numbers but the
normal distribution is continuous, and this adjusts for that mismatch.

**`PoissonStatModel`** — for STL, BLK, FG3M ([`models.py`](../ml/models.py#L104)).
These are low counts (0, 1, 2, 3…). A normal distribution fits them badly — it
allows negative values and treats them as symmetric, which they aren't. The
Poisson distribution is designed for "how many rare events in a window," so
it's the right shape. One model predicts the rate λ, and the probability comes
from the Poisson CDF.

### Calibration

A model can rank correctly but still have miscalibrated numbers. If you gather
every case where it said "70% chance" and only 55% actually happened, the
ordering is fine but the number is a lie — and for betting the number *is* the
product.

`calibrate_model()` ([`train.py`](../ml/train.py#L100)) fits an
**isotonic regression** on the holdout set: a second, tiny model that maps raw
probabilities to corrected ones. Isotonic just means "only allowed to go
upward" — it can bend the curve but never reorder predictions.

Calibrators are saved separately as `{stat}_calibrator.joblib`.

### Reading the metrics

From `ml/EVAL.md` and `ml/reports/`:

| Metric | Meaning | Direction |
| --- | --- | --- |
| **Accuracy** | How often the over/under call was right | higher |
| **Baseline** | Accuracy of always guessing over (or always under) | beat this |
| **Log loss** | Penalizes confident wrong answers heavily | lower |
| **Brier score** | Mean squared error of the probabilities | lower |

**Always compare accuracy to the baseline.** 77% sounds great until you notice
that always saying "under" gets 54% — the real skill is the 23-point gap. And
if a stat's baseline is 73% (as with BLK, where almost everyone goes under),
then 77% accuracy is a much smaller achievement than it looks.

`reports/calibration.png` plots predicted probability against actual outcome
rate. The diagonal is perfect. Bulges above or below the line mean systematic
over- or under-confidence.

---

## Part 2: This project's two model families

**This is the single most confusing thing in the codebase, so read this
section before touching anything in `ml/`.**

There are two completely different sets of models. They solve different
problems, take different inputs, and are **not interchangeable**.

| | Pregame model | Live in-game model |
| --- | --- | --- |
| Lives in | `ml/models/` | `backend/pred_models/` |
| Trained by | `ml/train.py` | `ml/preprocessing/` + `ml/models_*/` notebooks |
| Features | **51** — rolling averages, season stats, rest, opponent rating | **10** — clock, current points, current minutes, score margin |
| Predicts | Full-game total, as a distribution | *Remaining* production from this moment |
| Question | "Before tipoff, will she clear 17.5?" | "She has 12 with 8 minutes left — where does she finish?" |
| Used live? | **No** | **Yes** |

The pregame model explicitly **bans** in-game features — `seconds_remaining`,
`current_points`, `score_differential` are all in `banned_columns` inside
`assert_no_leakage()`. From its perspective those are leakage, because it's
supposed to predict before the game starts.

Those same fields are exactly what the live model consumes.

### The consequence

**You cannot copy `ml/models/*.joblib` into `backend/pred_models/`.** The
filenames match (`pts_model.joblib` in both places), which makes this an easy
and tempting mistake. It will not work:

- Different feature counts (51 vs 10) → the model errors on input shape.
- `ml/models.py` saves via `joblib.dump(self)`, a custom wrapper class.
  Unpickling needs `ml.models` importable, and the backend never imports `ml`.
- Both failures are caught and swallowed at
  [`model_runner.py:109`](../backend/services/live_props/model_runner.py#L109),
  which caches `None` and returns `0.0`. **You get zeros in the UI, not an
  error.**

If every projection is exactly `0.0`, this is why. Check the server log for
`[live_props] failed to load model`.

Wiring these two together properly — one artifact contract, feature schema
derived from `ml/features.py` instead of hand-copied — is unfinished work.

---

## Part 3: Running training

Only trains the **pregame** models. Takes a few minutes; most of it is the
first data download.

```bash
cd ml
python3 train.py
```

Use system `python3`, not the backend venv — the venv lacks `pyarrow` and
`matplotlib`.

### The seven stages

```
[1/7] Pull data        nba_api -> ml/data/*.parquet   (cached)
[2/7] Build features   raw stats -> 51 columns
[3/7] Temporal split   oldest 85% train / newest 15% test
[4/7] Train            2 XGBoost models per normal stat, 1 per count stat
[5/7] Calibrate        isotonic regression on holdout
[6/7] Evaluate         accuracy, log loss, Brier vs baseline
[7/7] Report           ml/reports/*.png + ml/EVAL.md
```

### Outputs

| Path | Contents |
| --- | --- |
| `ml/models/{stat}_model.joblib` | Trained models (6 stats) |
| `ml/models/{stat}_calibrator.joblib` | Probability calibrators |
| `ml/data/*.parquet` | Cached downloads |
| `ml/reports/calibration*.png` | Calibration plots |
| `ml/EVAL.md` | Metrics table |

### The cache trap

`data.py` caches downloads to `.parquet` and **reuses any file it finds**. Most
cache names include the season (`player_gamelogs_2026_RegularSeason.parquet`),
so different seasons don't collide.

**`features_cache.parquet` does not have a season or league in its name.** If
you switch leagues or change feature code, a stale one will be silently reused
and you'll train on the wrong data with no warning. Delete or move it after any
such change. (The NBA-era cache is parked in `ml/data/nba_archive/`.)

### Settings

All in [`config.py`](../ml/config.py):

| Setting | Current | Meaning |
| --- | --- | --- |
| `LEAGUE_ID` | `"10"` | `"10"` = WNBA, `"00"` = NBA |
| `SEASONS_REGULAR` | `["2024","2025","2026"]` | WNBA uses single-year keys |
| `HALF_LIFE_DAYS` | `180` | Time-decay half-life |
| `PLAYOFF_WEIGHT_MULTIPLIER` | `1.75` | Playoff sample boost |
| `ROLLING_WINDOWS` | `[5, 10, 20]` | Rolling average windows |
| `NORMAL_STATS` | `PTS, REB, AST` | Gaussian models |
| `COUNT_STATS` | `STL, BLK, FG3M` | Poisson models |
| `HOLDOUT_FRACTION` | `0.15` | Test set size |

### Current results (WNBA, 14,617 player-games)

| Stat | Accuracy | Baseline | Brier |
| --- | --- | --- | --- |
| PTS | 77.1% | 54.5% | 0.157 |
| BLK | 76.7% | 72.7% | 0.165 |
| AST | 74.4% | 49.0% | 0.176 |
| REB | 73.6% | 49.9% | 0.176 |
| FG3M | 71.8% | 47.2% | 0.194 |
| STL | 65.8% | 47.2% | 0.228 |

PTS, AST, and REB show a large margin over baseline. BLK's apparent 76.7% is
mostly the baseline — nearly everyone goes under — so it's much weaker than the
raw number suggests.

---

## Part 4: Things to be careful about

**Don't trust an unexplained accuracy jump.** If a change sends accuracy from
77% to 95%, assume leakage before celebrating. Look at what you added to the
feature list.

**Don't tune against the test set.** If you keep adjusting settings until the
holdout number goes up, you're fitting to the holdout and your metrics stop
meaning anything. Change things for a reason, then look.

**Retrain when the data moves.** Models trained mid-season don't know about
trades, injuries, or role changes since. There's no automatic retraining.

**Sample size is smaller than the NBA.** ~19k WNBA player-games across three
seasons vs ~75k for the NBA — fewer teams, ~44-game seasons. Expect noisier
estimates and be more skeptical of small metric differences.

**Never delete the leakage check to make training pass.** If it fires,
something is genuinely wrong with the features — or with the check's
assumptions. Understand which before changing either.
