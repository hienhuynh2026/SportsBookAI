"""
Prediction interface for the pregame player prop model.

Usage:
    from predict import predict_prob
    p_over, p_under = predict_prob(
        player_id=203999,
        stat="PTS",
        line=27.5,
        game_date="2026-05-13",
        is_playoff_game=True,
        opponent="BOS",
        is_home=True,
        rest_days=2,
        series_game_number=3,
    )
"""

import sys
import pathlib

ML_DIR = pathlib.Path(__file__).resolve().parent
if str(ML_DIR) not in sys.path:
    sys.path.insert(0, str(ML_DIR))

import numpy as np
import pandas as pd
import joblib

import config as cfg
from features import get_feature_columns
from models import NormalStatModel, PoissonStatModel


# ---------------------------------------------------------------------------
# Model + calibrator cache
# ---------------------------------------------------------------------------

_model_cache: dict[str, NormalStatModel | PoissonStatModel] = {}
_calibrator_cache: dict[str, object] = {}
_player_history_cache: pd.DataFrame | None = None


def _load_model(stat: str):
    if stat in _model_cache:
        return _model_cache[stat]

    path = cfg.MODELS_DIR / f"{stat.lower()}_model.joblib"
    if not path.exists():
        raise FileNotFoundError(f"Model not found: {path}. Run train.py first.")

    model = joblib.load(path)
    _model_cache[stat] = model
    return model


def _load_calibrator(stat: str):
    if stat in _calibrator_cache:
        return _calibrator_cache[stat]

    path = cfg.MODELS_DIR / f"{stat.lower()}_calibrator.joblib"
    if not path.exists():
        return None

    calibrator = joblib.load(path)
    _calibrator_cache[stat] = calibrator
    return calibrator


def _load_player_history() -> pd.DataFrame:
    """Load cached feature data if available."""
    global _player_history_cache
    if _player_history_cache is not None:
        return _player_history_cache

    cache_path = cfg.DATA_DIR / "features_cache.parquet"
    if cache_path.exists():
        _player_history_cache = pd.read_parquet(cache_path)
        return _player_history_cache

    return pd.DataFrame()


# ---------------------------------------------------------------------------
# Feature builder for a single prediction
# ---------------------------------------------------------------------------

def _build_single_prediction_features(
    player_id: int,
    stat: str,
    game_date: str,
    is_playoff_game: bool,
    opponent: str = "",
    is_home: bool = True,
    rest_days: int = 1,
    series_game_number: int = 0,
) -> pd.DataFrame:
    """
    Build a single-row feature DataFrame for prediction.
    Uses cached player history to compute rolling averages.
    """
    history = _load_player_history()
    feature_cols = get_feature_columns()

    if history.empty or player_id not in history["PLAYER_ID"].values:
        # No history available; return NaN features (model handles gracefully)
        row = {col: np.nan for col in feature_cols}
        row["is_playoffs"] = int(is_playoff_game)
        row["is_home"] = int(is_home)
        row["rest_days"] = rest_days
        row["is_back_to_back"] = int(rest_days <= 1)
        row["series_game_number"] = series_game_number
        return pd.DataFrame([row])

    # Get this player's history, sorted by date, up to game_date
    player_hist = history[history["PLAYER_ID"] == player_id].copy()
    if "GAME_DATE_PARSED" in player_hist.columns:
        game_dt = pd.Timestamp(game_date)
        player_hist = player_hist[player_hist["GAME_DATE_PARSED"] < game_dt]
        player_hist = player_hist.sort_values("GAME_DATE_PARSED")

    if player_hist.empty:
        row = {col: np.nan for col in feature_cols}
        row["is_playoffs"] = int(is_playoff_game)
        row["is_home"] = int(is_home)
        row["rest_days"] = rest_days
        row["is_back_to_back"] = int(rest_days <= 1)
        row["series_game_number"] = series_game_number
        return pd.DataFrame([row])

    # Use the most recent row's rolling features as-is, since they represent
    # the state heading into the next game after the last game played.
    # But we need to recompute rolling averages to include the last game.
    latest = player_hist.iloc[-1:].copy()
    row = {}

    for s in cfg.ALL_STATS:
        if s not in player_hist.columns:
            for w in cfg.ROLLING_WINDOWS:
                row[f"rolling_{s.lower()}_{w}"] = np.nan
                row[f"rolling_playoff_{s.lower()}_{w}"] = np.nan
            row[f"season_avg_{s.lower()}"] = np.nan
            continue

        vals = player_hist[s].values
        for w in cfg.ROLLING_WINDOWS:
            recent = vals[-w:] if len(vals) >= w else vals
            row[f"rolling_{s.lower()}_{w}"] = float(np.mean(recent)) if len(recent) > 0 else np.nan

            # Playoff rolling
            playoff_vals = player_hist[player_hist["is_playoffs"] == 1][s].values if "is_playoffs" in player_hist.columns else np.array([])
            playoff_recent = playoff_vals[-w:] if len(playoff_vals) >= w else playoff_vals
            row[f"rolling_playoff_{s.lower()}_{w}"] = float(np.mean(playoff_recent)) if len(playoff_recent) > 0 else np.nan

        row[f"season_avg_{s.lower()}"] = float(np.mean(vals)) if len(vals) > 0 else np.nan

    # Minutes rolling
    if "MIN_FLOAT" in player_hist.columns:
        min_vals = player_hist["MIN_FLOAT"].values
        recent_min = min_vals[-10:] if len(min_vals) >= 10 else min_vals
        row["rolling_min_10"] = float(np.mean(recent_min)) if len(recent_min) > 0 else np.nan
        row["rolling_min_10_filtered"] = row["rolling_min_10"]
    else:
        row["rolling_min_10"] = np.nan
        row["rolling_min_10_filtered"] = np.nan

    # Opponent defensive rating (use from latest data if available)
    row["opp_def_rating"] = latest["opp_def_rating"].values[0] if "opp_def_rating" in latest.columns else np.nan
    row["pace_estimate"] = latest["pace_estimate"].values[0] if "pace_estimate" in latest.columns else np.nan

    # Context features
    row["is_home"] = int(is_home)
    row["is_back_to_back"] = int(rest_days <= 1)
    row["rest_days"] = rest_days
    row["is_playoffs"] = int(is_playoff_game)
    row["series_game_number"] = series_game_number

    return pd.DataFrame([row])[feature_cols]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def predict_prob(
    player_id: int,
    stat: str,
    line: float,
    game_date: str,
    is_playoff_game: bool = False,
    opponent: str = "",
    is_home: bool = True,
    rest_days: int = 1,
    series_game_number: int = 0,
) -> tuple[float, float]:
    """
    Predict P(over) and P(under) for a player prop.

    Args:
        player_id: NBA player ID
        stat: one of PTS, REB, AST, STL, BLK, FG3M
        line: the betting line (e.g. 27.5)
        game_date: YYYY-MM-DD format
        is_playoff_game: whether this is a playoff game
        opponent: opponent team abbreviation (e.g. "BOS")
        is_home: whether the player's team is home
        rest_days: days since last game
        series_game_number: game number in playoff series (0 if not playoffs)

    Returns:
        (p_over, p_under) tuple of floats in [0, 1]
    """
    stat = stat.upper()
    if stat not in cfg.ALL_STATS:
        raise ValueError(f"Unknown stat: {stat}. Must be one of {cfg.ALL_STATS}")

    model = _load_model(stat)
    calibrator = _load_calibrator(stat)

    X = _build_single_prediction_features(
        player_id=player_id,
        stat=stat,
        game_date=game_date,
        is_playoff_game=is_playoff_game,
        opponent=opponent,
        is_home=is_home,
        rest_days=rest_days,
        series_game_number=series_game_number,
    )

    p_over_raw = model.predict_prob_over(X, line)[0]

    if calibrator is not None:
        p_over = float(calibrator.predict(np.clip([p_over_raw], 0.001, 0.999))[0])
    else:
        p_over = float(p_over_raw)

    p_over = max(0.01, min(0.99, p_over))
    p_under = 1.0 - p_over

    return round(p_over, 4), round(p_under, 4)


def predict_prob_batch(
    entries: list[dict],
) -> list[dict]:
    """
    Predict P(over) and P(under) for a batch of player props.

    Each entry dict must have keys:
        player_id, stat, line, game_date, is_playoff_game
    Optional keys: opponent, is_home, rest_days, series_game_number

    Returns list of dicts with original keys plus p_over, p_under.
    """
    results = []
    for entry in entries:
        try:
            p_over, p_under = predict_prob(
                player_id=entry["player_id"],
                stat=entry["stat"],
                line=entry["line"],
                game_date=entry["game_date"],
                is_playoff_game=entry.get("is_playoff_game", False),
                opponent=entry.get("opponent", ""),
                is_home=entry.get("is_home", True),
                rest_days=entry.get("rest_days", 1),
                series_game_number=entry.get("series_game_number", 0),
            )
            results.append({**entry, "p_over": p_over, "p_under": p_under})
        except Exception as e:
            results.append({**entry, "p_over": None, "p_under": None, "error": str(e)})

    return results
