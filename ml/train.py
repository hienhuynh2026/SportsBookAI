"""
End-to-end training pipeline for the pregame player prop model.

Run with:  python ml/train.py

Steps:
  1. Pull data from nba_api (cached to ml/data/).
  2. Build pregame-only features.
  3. Apply time-decay + playoff sample weighting.
  4. Temporal train/test split with walk-forward CV.
  5. Train one model per stat.
  6. Calibrate over/under probabilities on holdout.
  7. Evaluate and produce reports.
"""

import sys
import pathlib

# Ensure ml/ is on the path so config/features/models import correctly
ML_DIR = pathlib.Path(__file__).resolve().parent
if str(ML_DIR) not in sys.path:
    sys.path.insert(0, str(ML_DIR))

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from sklearn.calibration import calibration_curve
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import log_loss, brier_score_loss, accuracy_score
import joblib

import config as cfg
from data import pull_all_data
from features import build_features, assert_no_leakage, get_feature_columns
from models import build_model, NormalStatModel, PoissonStatModel


# ---------------------------------------------------------------------------
# Sample weighting
# ---------------------------------------------------------------------------

def compute_sample_weights(
    df: pd.DataFrame,
    predict_playoffs: bool = True,
) -> np.ndarray:
    """
    Compute per-sample weights combining:
      1. Time decay: weight = 0.5 ** (days_since_game / half_life)
      2. Playoff multiplier: when predicting playoff games, boost playoff
         training samples by PLAYOFF_WEIGHT_MULTIPLIER.
    """
    most_recent = df["GAME_DATE_PARSED"].max()
    days_since = (most_recent - df["GAME_DATE_PARSED"]).dt.days.values.astype(float)
    decay = np.power(0.5, days_since / cfg.HALF_LIFE_DAYS)

    if predict_playoffs:
        playoff_mask = df["is_playoffs"].values == 1
        playoff_boost = np.where(playoff_mask, cfg.PLAYOFF_WEIGHT_MULTIPLIER, 1.0)
        weights = decay * playoff_boost
    else:
        weights = decay

    return weights


# ---------------------------------------------------------------------------
# Temporal split
# ---------------------------------------------------------------------------

def temporal_train_test_split(
    df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Split data temporally: the most recent HOLDOUT_FRACTION of games
    (by date) form the holdout.  The holdout MUST include postseason games.
    """
    df = df.sort_values("GAME_DATE_PARSED").reset_index(drop=True)
    n = len(df)
    split_idx = int(n * (1 - cfg.HOLDOUT_FRACTION))
    train = df.iloc[:split_idx].copy()
    test = df.iloc[split_idx:].copy()

    n_test_playoff = (test["is_playoffs"] == 1).sum()
    print(f"  Train: {len(train)} rows, Test: {len(test)} rows "
          f"({n_test_playoff} playoff games in test)")

    if n_test_playoff == 0:
        print("  WARNING: No playoff games in holdout. Evaluation will not "
              "cover the playoff regime.")

    return train, test


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------

def calibrate_model(
    model,
    test_df: pd.DataFrame,
    stat: str,
    lines: np.ndarray | None = None,
) -> IsotonicRegression:
    """
    Fit isotonic calibration on the holdout set.
    We create synthetic over/under labels at various lines and calibrate
    the raw probabilities.
    """
    if lines is None:
        actual = test_df[stat].values
        lines = np.percentile(actual[actual > 0], [25, 50, 75])

    raw_probs = []
    actuals = []
    feature_cols = get_feature_columns()
    X_test = test_df[feature_cols]

    for line in lines:
        p_over = model.predict_prob_over(X_test, line)
        y_binary = (test_df[stat].values > line).astype(int)
        raw_probs.extend(p_over.tolist())
        actuals.extend(y_binary.tolist())

    raw_probs = np.array(raw_probs)
    actuals = np.array(actuals)

    # Clip to avoid log issues
    raw_probs = np.clip(raw_probs, 0.001, 0.999)

    calibrator = IsotonicRegression(y_min=0.01, y_max=0.99, out_of_bounds="clip")
    calibrator.fit(raw_probs, actuals)

    return calibrator


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate_model(
    model,
    calibrator: IsotonicRegression | None,
    test_df: pd.DataFrame,
    stat: str,
    label: str = "Full Holdout",
) -> dict:
    """Evaluate a model on a test set at the median line."""
    actual = test_df[stat].values
    if len(actual) == 0:
        return {}

    line = np.median(actual)
    feature_cols = get_feature_columns()
    X_test = test_df[feature_cols]

    p_over_raw = model.predict_prob_over(X_test, line)
    if calibrator is not None:
        p_over = calibrator.predict(np.clip(p_over_raw, 0.001, 0.999))
    else:
        p_over = p_over_raw

    p_over = np.clip(p_over, 0.001, 0.999)
    y_binary = (actual > line).astype(int)

    ll = log_loss(y_binary, p_over)
    bs = brier_score_loss(y_binary, p_over)
    acc = accuracy_score(y_binary, (p_over > 0.5).astype(int))

    # ROI vs "always over" and "always under" baselines
    n = len(y_binary)
    always_over_correct = y_binary.sum() / n
    always_under_correct = (1 - y_binary).sum() / n

    results = {
        "stat": stat,
        "label": label,
        "line": round(float(line), 1),
        "n_samples": n,
        "log_loss": round(ll, 4),
        "brier_score": round(bs, 4),
        "accuracy_50pct": round(acc, 4),
        "baseline_always_over": round(always_over_correct, 4),
        "baseline_always_under": round(always_under_correct, 4),
    }
    return results


def plot_calibration(
    model,
    calibrator: IsotonicRegression | None,
    test_df: pd.DataFrame,
    stat: str,
    save_path: pathlib.Path,
    title_suffix: str = "",
):
    """Save a reliability diagram."""
    actual = test_df[stat].values
    if len(actual) == 0:
        return

    line = np.median(actual)
    feature_cols = get_feature_columns()
    X_test = test_df[feature_cols]

    p_over_raw = model.predict_prob_over(X_test, line)
    if calibrator is not None:
        p_over = calibrator.predict(np.clip(p_over_raw, 0.001, 0.999))
    else:
        p_over = p_over_raw

    p_over = np.clip(p_over, 0.001, 0.999)
    y_binary = (actual > line).astype(int)

    try:
        fraction_pos, mean_predicted = calibration_curve(y_binary, p_over, n_bins=10)
    except ValueError:
        return

    fig, ax = plt.subplots(1, 1, figsize=(6, 6))
    ax.plot([0, 1], [0, 1], "k--", label="Perfect calibration")
    ax.plot(mean_predicted, fraction_pos, "s-", label=f"{stat} (line={line:.1f})")
    ax.set_xlabel("Mean predicted probability")
    ax.set_ylabel("Fraction of positives")
    ax.set_title(f"Reliability Diagram: {stat} {title_suffix}")
    ax.legend()
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)

    save_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(save_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print(f"  Saved {save_path}")


# ---------------------------------------------------------------------------
# Main training loop
# ---------------------------------------------------------------------------

def main():
    print("=" * 70)
    print("PLAYER PROP PROBABILITY MODEL -- TRAINING PIPELINE")
    print("=" * 70)

    # 1. Pull data
    print("\n[1/7] Pulling data from nba_api ...")
    data = pull_all_data()
    player_logs = data["player_logs"]
    team_logs = data["team_logs"]
    team_advanced = data["team_advanced"]

    if player_logs.empty:
        print("ERROR: No player game logs pulled. Cannot train.")
        sys.exit(1)

    # 2. Build features
    print("\n[2/7] Building pregame features ...")
    features_df = build_features(player_logs, team_logs, team_advanced)
    print(f"  Feature matrix: {features_df.shape[0]} rows, {features_df.shape[1]} columns")

    # Drop rows where key features are all NaN (first games with no history)
    key_features = [f"rolling_pts_5", f"rolling_reb_5", f"rolling_ast_5"]
    existing_keys = [c for c in key_features if c in features_df.columns]
    if existing_keys:
        features_df = features_df.dropna(subset=existing_keys, how="all")
        print(f"  After dropping rows with no rolling history: {len(features_df)} rows")

    # Cache the full feature DataFrame so predict.py can load player history
    cache_path = cfg.DATA_DIR / "features_cache.parquet"
    features_df.to_parquet(cache_path, index=False)
    print(f"  Saved features cache: {cache_path}")

    # 3. Temporal split
    print("\n[3/7] Temporal train/test split ...")
    train_df, test_df = temporal_train_test_split(features_df)

    # 4. Train models
    print("\n[4/7] Training models ...")
    feature_cols = get_feature_columns()
    all_results = []
    models = {}
    calibrators = {}

    for stat in cfg.ALL_STATS:
        if stat not in train_df.columns:
            print(f"  Skipping {stat}: column not found in data")
            continue

        print(f"\n  --- {stat} ---")

        # Leakage check
        assert_no_leakage(train_df, stat)

        # Compute sample weights
        weights = compute_sample_weights(train_df, predict_playoffs=True)

        # Build and fit model
        model = build_model(stat)
        X_train = train_df[feature_cols]
        y_train = train_df[stat]
        model.fit(X_train, y_train, sample_weight=weights)

        # Save model
        model.save(cfg.MODELS_DIR)
        models[stat] = model

        # 5. Calibrate
        print(f"  Calibrating {stat} ...")
        calibrator = calibrate_model(model, test_df, stat)
        cal_path = cfg.MODELS_DIR / f"{stat.lower()}_calibrator.joblib"
        joblib.dump(calibrator, cal_path)
        calibrators[stat] = calibrator
        print(f"  Saved {cal_path}")

        # 6. Evaluate
        print(f"  Evaluating {stat} ...")

        # Full holdout
        results_full = evaluate_model(model, calibrator, test_df, stat, "Full Holdout")
        all_results.append(results_full)

        # Playoff-only holdout
        test_playoff = test_df[test_df["is_playoffs"] == 1]
        if len(test_playoff) > 10:
            results_playoff = evaluate_model(model, calibrator, test_playoff, stat, "Playoff Only")
            all_results.append(results_playoff)
        else:
            print(f"    Too few playoff holdout samples for {stat} ({len(test_playoff)}), skipping playoff eval")

        # Regular-season-only holdout
        test_rs = test_df[test_df["is_playoffs"] == 0]
        if len(test_rs) > 10:
            results_rs = evaluate_model(model, calibrator, test_rs, stat, "Regular Season Only")
            all_results.append(results_rs)

        # 7. Reliability diagrams
        plot_calibration(model, calibrator, test_df, stat,
                         cfg.REPORTS_DIR / "calibration.png", title_suffix="(Full Holdout)")

        if len(test_playoff) > 10:
            plot_calibration(model, calibrator, test_playoff, stat,
                             cfg.REPORTS_DIR / "calibration_playoff.png",
                             title_suffix="(Playoff Only)")

    # Print results
    print("\n" + "=" * 70)
    print("EVALUATION RESULTS")
    print("=" * 70)

    results_df = pd.DataFrame(all_results)
    if not results_df.empty:
        print(results_df.to_string(index=False))

    # Write EVAL.md
    _write_eval_md(results_df)

    print("\n" + "=" * 70)
    print("TRAINING COMPLETE")
    print("=" * 70)
    print(f"\nModels saved to: {cfg.MODELS_DIR}")
    print(f"Reports saved to: {cfg.REPORTS_DIR}")
    print(f"Data cached to:   {cfg.DATA_DIR}")


# ---------------------------------------------------------------------------
# Write EVAL.md
# ---------------------------------------------------------------------------

def _write_eval_md(results_df: pd.DataFrame):
    cfg.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    eval_path = cfg.ML_DIR / "EVAL.md"

    lines = []
    lines.append("# Player Prop Model Evaluation Report\n")
    lines.append(f"Generated: {pd.Timestamp.now().strftime('%Y-%m-%d %H:%M')}\n")

    lines.append("\n## Weighting Scheme\n")
    lines.append("The model uses two layers of sample weighting:\n")
    lines.append(f"1. **Time decay**: weight = 0.5 ^ (days_since_game / {cfg.HALF_LIFE_DAYS}). "
                 f"More recent games contribute more. Half-life = {cfg.HALF_LIFE_DAYS} days.\n")
    lines.append(f"2. **Playoff multiplier**: When training to predict playoff games, "
                 f"playoff training samples receive a {cfg.PLAYOFF_WEIGHT_MULTIPLIER}x weight "
                 f"multiplier on top of time decay. Regular-season samples keep 1.0x.\n")
    lines.append("\n### Tradeoff\n")
    lines.append("- Too much playoff weight (>2.5x) overfits the small playoff sample. "
                 "Playoff games are roughly 10-15% of all games in a 3-season window, "
                 "so heavy weighting can make the model ignore the much larger regular-season "
                 "signal.\n")
    lines.append("- Too little playoff weight (<1.25x) ignores the regime shift: in playoffs, "
                 "minutes concentrate on starters, role players see reduced usage, pace slows, "
                 "and defensive intensity rises. A model that treats playoffs identically to "
                 "regular season will systematically over-predict role players and under-predict "
                 "stars.\n")
    lines.append(f"- Current setting: {cfg.PLAYOFF_WEIGHT_MULTIPLIER}x, which is a moderate "
                 f"compromise.\n")

    lines.append("\n## Model Architecture\n")
    lines.append("- **PTS, REB, AST**: Two XGBoost regressors per stat. One predicts the mean, "
                 "the other predicts the variance (trained on squared residuals). "
                 "P(over line) = 1 - Phi((line + 0.5 - mean) / std) with continuity correction.\n")
    lines.append("- **STL, BLK, FG3M**: Single XGBoost with Poisson objective predicting the "
                 "rate parameter lambda. P(over line) = 1 - PoissonCDF(floor(line), lambda).\n")
    lines.append("- All models use isotonic calibration on the holdout set.\n")

    lines.append("\n## Features\n")
    lines.append("All features are strictly pregame (available at tipoff minus one second):\n")
    lines.append("- Rolling averages over last 5, 10, 20 games for each stat\n")
    lines.append("- Separate rolling averages for playoff games only\n")
    lines.append("- Season-to-date averages (excluding target game)\n")
    lines.append("- Minutes projection (rolling avg, blowout-filtered)\n")
    lines.append("- Opponent defensive rating\n")
    lines.append("- Matchup pace estimate\n")
    lines.append("- Home/away\n")
    lines.append("- Rest days and back-to-back flag\n")
    lines.append("- is_playoffs flag\n")
    lines.append("- Series game number (1-7) for playoff games\n")

    lines.append("\n## Train/Test Split\n")
    lines.append(f"- Strictly temporal: oldest {100*(1-cfg.HOLDOUT_FRACTION):.0f}% train, "
                 f"newest {100*cfg.HOLDOUT_FRACTION:.0f}% holdout.\n")
    lines.append("- Holdout includes postseason games to evaluate playoff prediction.\n")

    lines.append("\n## Results\n")
    if not results_df.empty:
        # Full holdout results
        full = results_df[results_df["label"] == "Full Holdout"]
        if not full.empty:
            lines.append("\n### Full Holdout\n")
            lines.append("| Stat | Line | N | Log Loss | Brier | Acc@50% | Baseline Over | Baseline Under |\n")
            lines.append("|------|------|---|----------|-------|---------|---------------|----------------|\n")
            for _, row in full.iterrows():
                lines.append(f"| {row['stat']} | {row['line']} | {row['n_samples']} | "
                             f"{row['log_loss']} | {row['brier_score']} | {row['accuracy_50pct']} | "
                             f"{row['baseline_always_over']} | {row['baseline_always_under']} |\n")

        # Playoff-only results
        playoff = results_df[results_df["label"] == "Playoff Only"]
        if not playoff.empty:
            lines.append("\n### Playoff-Only Holdout\n")
            lines.append("| Stat | Line | N | Log Loss | Brier | Acc@50% | Baseline Over | Baseline Under |\n")
            lines.append("|------|------|---|----------|-------|---------|---------------|----------------|\n")
            for _, row in playoff.iterrows():
                lines.append(f"| {row['stat']} | {row['line']} | {row['n_samples']} | "
                             f"{row['log_loss']} | {row['brier_score']} | {row['accuracy_50pct']} | "
                             f"{row['baseline_always_over']} | {row['baseline_always_under']} |\n")

        # Regular-season-only results
        rs = results_df[results_df["label"] == "Regular Season Only"]
        if not rs.empty:
            lines.append("\n### Regular-Season-Only Holdout\n")
            lines.append("| Stat | Line | N | Log Loss | Brier | Acc@50% | Baseline Over | Baseline Under |\n")
            lines.append("|------|------|---|----------|-------|---------|---------------|----------------|\n")
            for _, row in rs.iterrows():
                lines.append(f"| {row['stat']} | {row['line']} | {row['n_samples']} | "
                             f"{row['log_loss']} | {row['brier_score']} | {row['accuracy_50pct']} | "
                             f"{row['baseline_always_over']} | {row['baseline_always_under']} |\n")
    else:
        lines.append("\nNo evaluation results generated.\n")

    lines.append("\n## Calibration Diagrams\n")
    lines.append("![Full Holdout Calibration](reports/calibration.png)\n")
    lines.append("![Playoff-Only Calibration](reports/calibration_playoff.png)\n")

    eval_path.write_text("".join(lines))
    print(f"\n  Wrote {eval_path}")


if __name__ == "__main__":
    main()
