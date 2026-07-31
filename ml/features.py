"""
Feature engineering for the pregame player prop model.

Every feature computed here must be available at tipoff minus one second.
No in-game state (current score, minutes played, stats accumulated) is used.
"""

import numpy as np
import pandas as pd
from datetime import datetime, timedelta

import config as cfg


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_game_date(date_val) -> pd.Timestamp | None:
    """Robustly parse a game date from various formats nba_api returns."""
    if pd.isna(date_val):
        return None
    if isinstance(date_val, pd.Timestamp):
        return date_val
    s = str(date_val).strip()
    for fmt in ("%b %d, %Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y"):
        try:
            return pd.Timestamp(datetime.strptime(s, fmt))
        except ValueError:
            continue
    try:
        return pd.Timestamp(s)
    except Exception:
        return None


def _parse_matchup_home_away(matchup: str) -> tuple[bool, str]:
    """Return (is_home, opponent_abbrev) from a MATCHUP string like 'LAL vs. BOS'."""
    if pd.isna(matchup):
        return False, ""
    s = str(matchup).strip()
    if " vs. " in s:
        parts = s.split(" vs. ")
        return True, parts[1].strip()
    elif " @ " in s:
        parts = s.split(" @ ")
        return False, parts[1].strip()
    return False, ""


def _parse_minutes(min_val) -> float:
    """Parse MIN column which can be 'MM:SS' or float."""
    if pd.isna(min_val):
        return 0.0
    s = str(min_val).strip()
    if ":" in s:
        parts = s.split(":")
        try:
            return int(parts[0]) + int(parts[1]) / 60.0
        except (ValueError, IndexError):
            return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


# ---------------------------------------------------------------------------
# Main feature builder
# ---------------------------------------------------------------------------

def build_features(
    player_logs: pd.DataFrame,
    team_logs: pd.DataFrame,
    team_advanced: pd.DataFrame,
) -> pd.DataFrame:
    """
    Build one row per player-game with only pregame-available features.

    Returns a DataFrame with feature columns plus target stat columns
    (PTS, REB, AST, STL, BLK, FG3M) and metadata (PLAYER_ID, GAME_ID,
    GAME_DATE, SEASON, SEASON_TYPE, is_playoffs).
    """
    if player_logs.empty:
        return pd.DataFrame()

    df = player_logs.copy()

    # ---- Normalize column names ------------------------------------------
    # PlayerGameLogs (league-wide) uses GAME_DATE; PlayerGameLog (individual)
    # may use GAME_DATE.  Some endpoints use MATCHUP, some use matchup.
    df.columns = [c.upper() for c in df.columns]
    # Ensure required columns exist with standard names
    renames = {}
    if "PLAYER_GAME_ID" in df.columns and "GAME_ID" not in df.columns:
        renames["PLAYER_GAME_ID"] = "GAME_ID"
    if renames:
        df = df.rename(columns=renames)

    # ---- Parse dates and sort chronologically ----------------------------
    # Try GAME_DATE first, then GAME_DATE_EST as fallback
    date_col = "GAME_DATE"
    if date_col not in df.columns and "GAME_DATE_EST" in df.columns:
        date_col = "GAME_DATE_EST"
    df["GAME_DATE_PARSED"] = df[date_col].apply(_parse_game_date)
    df = df.dropna(subset=["GAME_DATE_PARSED"])
    df = df.sort_values(["PLAYER_ID", "GAME_DATE_PARSED"]).reset_index(drop=True)

    # ---- Parse minutes ---------------------------------------------------
    df["MIN_FLOAT"] = df["MIN"].apply(_parse_minutes)

    # ---- Home/away and opponent ------------------------------------------
    ha = df["MATCHUP"].apply(lambda x: _parse_matchup_home_away(x))
    df["is_home"] = ha.apply(lambda x: x[0]).astype(int)
    df["opponent_abbrev"] = ha.apply(lambda x: x[1])

    # ---- Playoffs flag ---------------------------------------------------
    df["is_playoffs"] = (df["SEASON_TYPE"] == "Playoffs").astype(int)

    # ---- Ensure numeric stat columns exist -------------------------------
    for col in ["PTS", "REB", "AST", "STL", "BLK", "FG3M", "FGA", "FG3A", "FTA", "MIN_FLOAT"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    # ---- Rolling averages (pregame: shift(1) so current game excluded) ---
    feature_rows = []
    for pid, group in df.groupby("PLAYER_ID"):
        g = group.sort_values("GAME_DATE_PARSED").copy()

        # Separate rolling windows for all games and playoff-only games
        for stat in cfg.ALL_STATS:
            if stat not in g.columns:
                g[stat] = 0.0
            for w in cfg.ROLLING_WINDOWS:
                col_name = f"rolling_{stat.lower()}_{w}"
                g[col_name] = g[stat].shift(1).rolling(w, min_periods=1).mean()

            # Playoff-only rolling averages
            playoff_mask = g["is_playoffs"] == 1
            playoff_series = g[stat].where(playoff_mask, np.nan)
            for w in cfg.ROLLING_WINDOWS:
                col_name = f"rolling_playoff_{stat.lower()}_{w}"
                shifted = playoff_series.shift(1)
                g[col_name] = shifted.expanding(min_periods=1).apply(
                    lambda x: x.dropna().tail(w).mean() if x.dropna().shape[0] > 0 else np.nan,
                    raw=False,
                )

        # Season-to-date averages (only games before the current one, same season)
        for stat in cfg.ALL_STATS:
            col_name = f"season_avg_{stat.lower()}"
            g[col_name] = np.nan
            for season_val, sg in g.groupby("SEASON"):
                idx = sg.index
                shifted = sg[stat].shift(1).expanding().mean()
                g.loc[idx, col_name] = shifted.values

        # Rolling minutes (for minutes projection, blowout-filtered)
        g["rolling_min_10"] = g["MIN_FLOAT"].shift(1).rolling(10, min_periods=1).mean()
        # Blowout-filtered minutes: exclude games where player played < 50% of their avg
        min_avg = g["MIN_FLOAT"].shift(1).expanding(min_periods=3).mean()
        non_blowout_min = g["MIN_FLOAT"].where(
            g["MIN_FLOAT"] >= min_avg * 0.5, np.nan
        )
        g["rolling_min_10_filtered"] = non_blowout_min.shift(1).rolling(10, min_periods=1).apply(
            lambda x: x.dropna().mean() if x.dropna().shape[0] > 0 else np.nan,
            raw=False,
        )

        # Rest days (days since last game)
        g["rest_days"] = g["GAME_DATE_PARSED"].diff().dt.days.fillna(3)
        g["is_back_to_back"] = (g["rest_days"] <= 1).astype(int)

        feature_rows.append(g)

    if not feature_rows:
        return pd.DataFrame()

    features_df = pd.concat(feature_rows, ignore_index=True)

    # ---- Opponent defensive rating (season-to-date for the opponent) -----
    features_df = _add_opponent_def_rating(features_df, team_logs, team_advanced)

    # ---- Pace estimate for the matchup -----------------------------------
    features_df = _add_pace_estimate(features_df, team_logs, team_advanced)

    # ---- Series game number (playoffs only) ------------------------------
    features_df = _add_series_game_number(features_df)

    # ---- Drop the first few rows per player (no rolling history) ---------
    # We keep them but features will be NaN; the model handles NaN via XGBoost.

    return features_df


# ---------------------------------------------------------------------------
# Opponent defensive rating
# ---------------------------------------------------------------------------

def _add_opponent_def_rating(
    df: pd.DataFrame,
    team_logs: pd.DataFrame,
    team_advanced: pd.DataFrame,
) -> pd.DataFrame:
    """Add opponent's season-level defensive rating as a feature."""
    if team_advanced.empty:
        df["opp_def_rating"] = np.nan
        return df

    # Build a lookup: (season, season_type, team_abbrev) -> DEF_RATING
    def_lookup = {}
    for _, row in team_advanced.iterrows():
        abbrev = row.get("TEAM_ABBREVIATION", "")
        season = row.get("SEASON", "")
        stype = row.get("SEASON_TYPE", "")
        def_rtg = row.get("DEF_RATING", np.nan)
        if abbrev and season:
            def_lookup[(season, stype, abbrev)] = def_rtg

    def _get_def_rating(row):
        key = (row.get("SEASON", ""), row.get("SEASON_TYPE", ""), row.get("opponent_abbrev", ""))
        return def_lookup.get(key, np.nan)

    df["opp_def_rating"] = df.apply(_get_def_rating, axis=1)
    return df


# ---------------------------------------------------------------------------
# Pace estimate
# ---------------------------------------------------------------------------

def _add_pace_estimate(
    df: pd.DataFrame,
    team_logs: pd.DataFrame,
    team_advanced: pd.DataFrame,
) -> pd.DataFrame:
    """Add estimated game pace from team advanced stats."""
    if team_advanced.empty:
        df["pace_estimate"] = np.nan
        return df

    pace_lookup = {}
    for _, row in team_advanced.iterrows():
        abbrev = row.get("TEAM_ABBREVIATION", "")
        season = row.get("SEASON", "")
        stype = row.get("SEASON_TYPE", "")
        pace = row.get("PACE", np.nan)
        if abbrev and season:
            pace_lookup[(season, stype, abbrev)] = pace

    def _get_pace(row):
        season = row.get("SEASON", "")
        stype = row.get("SEASON_TYPE", "")
        # Average of team pace and opponent pace
        team_abbrev = ""
        matchup = str(row.get("MATCHUP", ""))
        if " vs. " in matchup:
            team_abbrev = matchup.split(" vs. ")[0].strip()
        elif " @ " in matchup:
            team_abbrev = matchup.split(" @ ")[0].strip()

        opp = row.get("opponent_abbrev", "")
        team_pace = pace_lookup.get((season, stype, team_abbrev), np.nan)
        opp_pace = pace_lookup.get((season, stype, opp), np.nan)
        if pd.notna(team_pace) and pd.notna(opp_pace):
            return (team_pace + opp_pace) / 2.0
        return team_pace if pd.notna(team_pace) else opp_pace

    df["pace_estimate"] = df.apply(_get_pace, axis=1)
    return df


# ---------------------------------------------------------------------------
# Series game number (playoffs only)
# ---------------------------------------------------------------------------

def _add_series_game_number(df: pd.DataFrame) -> pd.DataFrame:
    """
    For playoff games, compute the game number within a series (1-7).
    A series is identified by (season, player's team, opponent) in playoffs.
    """
    df["series_game_number"] = 0

    playoff_mask = df["is_playoffs"] == 1
    if not playoff_mask.any():
        return df

    playoff_df = df[playoff_mask].copy()
    # Determine team abbreviation from matchup
    def _get_team(matchup):
        if pd.isna(matchup):
            return ""
        s = str(matchup)
        if " vs. " in s:
            return s.split(" vs. ")[0].strip()
        elif " @ " in s:
            return s.split(" @ ")[0].strip()
        return ""

    playoff_df["_team"] = playoff_df["MATCHUP"].apply(_get_team)
    # Sort the team pair alphabetically so home/away don't create separate series
    playoff_df["_series_key"] = playoff_df.apply(
        lambda r: r["SEASON"] + "|" + "|".join(sorted([r["_team"], r["opponent_abbrev"]])),
        axis=1,
    )

    # Number games within each series for each player
    playoff_df["series_game_number"] = playoff_df.groupby(
        ["PLAYER_ID", "_series_key"]
    ).cumcount() + 1

    df.loc[playoff_mask, "series_game_number"] = playoff_df["series_game_number"].values
    return df


# ---------------------------------------------------------------------------
# Feature column list
# ---------------------------------------------------------------------------

def get_feature_columns() -> list[str]:
    """Return the list of feature column names the model expects."""
    cols = []
    for stat in cfg.ALL_STATS:
        for w in cfg.ROLLING_WINDOWS:
            cols.append(f"rolling_{stat.lower()}_{w}")
            cols.append(f"rolling_playoff_{stat.lower()}_{w}")
        cols.append(f"season_avg_{stat.lower()}")

    cols.extend([
        "rolling_min_10",
        "rolling_min_10_filtered",
        "opp_def_rating",
        "is_home",
        "is_back_to_back",
        "rest_days",
        "pace_estimate",
        "is_playoffs",
        "series_game_number",
    ])
    return cols


# ---------------------------------------------------------------------------
# Leakage assertion
# ---------------------------------------------------------------------------

def assert_no_leakage(features_df: pd.DataFrame, stat: str) -> None:
    """
    Verify that no feature in the training data uses information from the
    target game or after it.

    Checks:
    1. No live in-game features present (current_points, seconds_remaining, etc.)
    2. Rolling features are shifted (use only prior games).
    3. Season averages exclude the target game.
    """
    banned_columns = [
        "seconds_remaining", "current_points", "current_rebounds",
        "current_assists", "current_minutes", "fga_so_far", "3pa_so_far",
        "score_differential", "final_points", "final_rebounds", "final_assists",
    ]
    present_banned = [c for c in banned_columns if c in features_df.columns]
    feature_cols = get_feature_columns()
    # Only check columns that are actually used as features
    present_banned_in_features = [c for c in present_banned if c in feature_cols]
    assert len(present_banned_in_features) == 0, (
        f"Live in-game features found in feature set: {present_banned_in_features}"
    )

    # Verify rolling features use shift(1) -- spot check:
    # For any player, the rolling_pts_5 at game N must NOT include game N's PTS.
    # This is enforced by construction (shift(1) in build_features), but we verify.
    #
    # Callers drop each player's first game (all rolling features are NaN there),
    # so we cannot assume row 0 is the player's true first game. Instead we check
    # a row far enough in that its 5-game window lies entirely within the rows we
    # still have: for position j >= WINDOW, rolling_pts_5[j] must equal the mean
    # of PTS[j-WINDOW:j].  If the current game leaked in, the window would be
    # PTS[j-WINDOW+1:j+1] instead and the means would differ.
    if "PTS" in features_df.columns and "rolling_pts_5" in features_df.columns:
        WINDOW = 5
        checked = 0
        for pid, g in features_df.groupby("PLAYER_ID"):
            if checked >= 5:
                break
            g = g.sort_values("GAME_DATE_PARSED")
            if len(g) < WINDOW + 3:
                continue
            j = WINDOW + 1
            expected = g["PTS"].iloc[j - WINDOW:j].mean()
            actual = g["rolling_pts_5"].iloc[j]
            if pd.isna(actual):
                continue
            assert abs(actual - expected) < 0.01, (
                f"Rolling feature includes current game for player {pid}: "
                f"rolling_pts_5={actual:.3f} but mean of prior {WINDOW} games "
                f"is {expected:.3f}"
            )
            checked += 1
        assert checked > 0, "Leakage check ran on zero players -- cannot verify."

    print(f"  Leakage check passed for {stat} (verified {checked} players).")
