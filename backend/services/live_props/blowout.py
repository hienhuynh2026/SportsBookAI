"""
Minutes-aware blowout adjustment for live player prop predictions.

In blowouts, starters get pulled early — often sitting the entire 4th
quarter.  The XGBoost model sees score_differential as a feature, but
it learned from aggregate patterns and can still over-project when the
lead is extreme.  This module applies an explicit guardrail:

1. Estimate the player's *expected remaining minutes* from their
   season_mpg, minutes already played, and game clock.
2. Reduce those minutes when the score differential signals a blowout.
3. Scale the raw model prediction proportionally.
4. Cap at a per-minute production rate to prevent outliers.
"""

from __future__ import annotations

_BLOWOUT_LEAD_THRESHOLD = 20
_BLOWOUT_TIME_CUTOFF_MIN = 4.0
_STARTER_MAX_REDUCTION = 0.65
_BENCH_MAX_REDUCTION = 0.20
_RATE_CAP_BUFFER = 1.5

_SEASON_STAT_KEY = {
    "pts": "season_ppg",
    "reb": "season_rebounds",
    "ast": "season_assists",
}


def _estimate_remaining_minutes(
    season_mpg: float,
    current_minutes: float,
    game_minutes_remaining: float,
) -> float:
    normal = max(0.0, season_mpg - current_minutes)
    return min(normal, game_minutes_remaining)


def _blowout_reduction(
    abs_lead: float,
    game_minutes_remaining: float,
    is_starter: bool,
) -> float:
    if abs_lead < _BLOWOUT_LEAD_THRESHOLD or game_minutes_remaining < _BLOWOUT_TIME_CUTOFF_MIN:
        return 0.0

    lead_severity = min((abs_lead - _BLOWOUT_LEAD_THRESHOLD) / 20.0, 1.0)
    time_severity = min(game_minutes_remaining / 12.0, 1.0)
    max_reduction = _STARTER_MAX_REDUCTION if is_starter else _BENCH_MAX_REDUCTION

    return lead_severity * time_severity * max_reduction


def apply_blowout_adjustment(
    raw_prediction: float,
    stat: str,
    features: dict[str, float],
    season_mpg: float,
    is_starter: bool,
) -> float:
    """Scale a raw 'remaining stat' prediction for blowout minutes loss.

    Parameters
    ----------
    raw_prediction : Model output (predicted remaining PTS/REB/AST).
    stat : One of "pts", "reb", "ast".
    features : The same feature dict passed to the model — must contain
               seconds_remaining, current_minutes, score_differential,
               and the relevant season average key.
    season_mpg : Player's season minutes per game.
    is_starter : Whether this player is in the starting lineup.
    """
    seconds_remaining = features.get("seconds_remaining", 0.0)
    current_minutes = features.get("current_minutes", 0.0)
    score_diff = features.get("score_differential", 0.0)
    game_minutes_remaining = seconds_remaining / 60.0

    if game_minutes_remaining <= 0 or season_mpg <= 0:
        return raw_prediction

    normal_remaining = _estimate_remaining_minutes(
        season_mpg, current_minutes, game_minutes_remaining,
    )
    if normal_remaining <= 0:
        return 0.0

    reduction = _blowout_reduction(abs(score_diff), game_minutes_remaining, is_starter)
    adjusted_remaining = normal_remaining * (1.0 - reduction)
    minutes_ratio = adjusted_remaining / normal_remaining

    adjusted = raw_prediction * minutes_ratio

    season_key = _SEASON_STAT_KEY.get(stat)
    if season_key and season_mpg > 0:
        season_per_game = features.get(season_key, 0.0)
        per_minute_rate = season_per_game / season_mpg
        rate_cap = per_minute_rate * adjusted_remaining * _RATE_CAP_BUFFER
        adjusted = min(adjusted, rate_cap)

    return max(0.0, round(adjusted, 1))
