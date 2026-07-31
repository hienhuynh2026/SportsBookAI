"""
Central configuration for the player prop probability model.
All tunable knobs live here so they are easy to find and adjust.
"""

# ---- League ------------------------------------------------------------------
# stats.nba.com LeagueID: "00" = NBA, "10" = WNBA.
LEAGUE_ID = "10"

# ---- Seasons to pull --------------------------------------------------------
# WNBA seasons are keyed by a single calendar year, not the NBA's "2025-26".
# Current season + two prior seasons for volume.
SEASONS_REGULAR = ["2024", "2025", "2026"]
# 2026 playoffs have not started yet; the pull tolerates empty results.
SEASONS_PLAYOFF = ["2024", "2025", "2026"]

# ---- API rate limiting -------------------------------------------------------
API_DELAY_SECONDS = 0.6

# ---- Time-decay weighting ----------------------------------------------------
# weight = 0.5 ** (days_since_game / HALF_LIFE_DAYS)
HALF_LIFE_DAYS = 180

# ---- Playoff weight multiplier -----------------------------------------------
# When predicting a playoff game, playoff training samples get this extra multiplier
# on top of the time-decay weight.  Regular-season samples keep weight=1.0 * decay.
# Range to search during tuning (the default is used when not tuning).
PLAYOFF_WEIGHT_MULTIPLIER = 1.75
PLAYOFF_WEIGHT_MULTIPLIER_RANGE = (1.25, 2.5)

# ---- Rolling window sizes ----------------------------------------------------
ROLLING_WINDOWS = [5, 10, 20]

# ---- Stats we model ----------------------------------------------------------
# "normal" stats get a Gaussian model; "count" stats get Poisson/NegBin.
NORMAL_STATS = ["PTS", "REB", "AST"]
COUNT_STATS = ["STL", "BLK", "FG3M"]
ALL_STATS = NORMAL_STATS + COUNT_STATS

# ---- Paths -------------------------------------------------------------------
import pathlib

ML_DIR = pathlib.Path(__file__).resolve().parent
DATA_DIR = ML_DIR / "data"
MODELS_DIR = ML_DIR / "models"
REPORTS_DIR = ML_DIR / "reports"

# ---- Holdout -----------------------------------------------------------------
# Fraction of the most recent games to hold out as final test set.
# This MUST include postseason games so we evaluate playoff accuracy.
HOLDOUT_FRACTION = 0.15
