"""
Data acquisition layer.  Pulls player game logs, team game logs, and metadata
from nba_api, caches everything to ml/data/ as parquet files.
"""

import time
import pathlib

import pandas as pd
from nba_api.stats.endpoints import (
    playergamelog,
    leaguegamefinder,
    leaguedashteamstats,
)

import config as cfg


def _sleep():
    time.sleep(cfg.API_DELAY_SECONDS)


def _cache_path(name: str) -> pathlib.Path:
    cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return cfg.DATA_DIR / f"{name}.parquet"


def _load_cache(name: str) -> pd.DataFrame | None:
    p = _cache_path(name)
    if p.exists():
        print(f"  [cache hit] {p.name}")
        return pd.read_parquet(p)
    return None


def _save_cache(df: pd.DataFrame, name: str) -> None:
    p = _cache_path(name)
    df.to_parquet(p, index=False)
    print(f"  [cached] {p.name}  ({len(df)} rows)")


# ---------------------------------------------------------------------------
# Player game logs
# ---------------------------------------------------------------------------

def _fetch_player_game_logs_via_individual(season: str, season_type: str) -> pd.DataFrame:
    """
    Fallback: pull game logs one player at a time.
    Slow but reliable. Only pulls players who had meaningful minutes.
    """
    from nba_api.stats.endpoints import leaguedashplayerstats

    _sleep()
    try:
        dash = leaguedashplayerstats.LeagueDashPlayerStats(
            season=season,
            season_type_all_star=season_type,
            per_mode_detailed="PerGame",
            league_id_nullable=cfg.LEAGUE_ID,
        )
        all_players = dash.get_data_frames()[0]
    except Exception as e:
        print(f"    LeagueDashPlayerStats failed: {e}")
        return pd.DataFrame()

    # Only pull players with >= 10 games and >= 10 mpg to limit API calls
    all_players["GP"] = pd.to_numeric(all_players["GP"], errors="coerce").fillna(0)
    all_players["MIN"] = pd.to_numeric(all_players["MIN"], errors="coerce").fillna(0)
    qualified = all_players[(all_players["GP"] >= 10) & (all_players["MIN"] >= 10)]
    player_ids = qualified["PLAYER_ID"].unique().tolist()
    print(f"    Pulling game logs for {len(player_ids)} qualified players ...")

    frames = []
    for i, pid in enumerate(player_ids):
        if i % 50 == 0 and i > 0:
            print(f"    ... {i}/{len(player_ids)} players")
        try:
            _sleep()
            gl = playergamelog.PlayerGameLog(
                player_id=str(pid),
                season=season,
                season_type_all_star=season_type,
            )
            df = gl.get_data_frames()[0]
            if not df.empty:
                df["PLAYER_ID"] = pid
                frames.append(df)
        except Exception as e:
            continue

    if not frames:
        return pd.DataFrame()

    return pd.concat(frames, ignore_index=True)


def fetch_player_game_logs(season: str, season_type: str) -> pd.DataFrame:
    """
    Fetch all player game logs for a season + season type.
    Tries the league-wide PlayerGameLogs endpoint first (single API call),
    falls back to individual player pulls if that endpoint is not available.
    """
    tag = season_type.replace(" ", "")
    cache_name = f"player_gamelogs_{season}_{tag}"
    cached = _load_cache(cache_name)
    if cached is not None:
        return cached

    print(f"  Pulling player game logs: {season} {season_type} ...")

    # Try the league-wide endpoint first (one call for all players)
    try:
        from nba_api.stats.endpoints import playergamelogs
        _sleep()
        pgl = playergamelogs.PlayerGameLogs(
            season_nullable=season,
            season_type_nullable=season_type,
            league_id_nullable=cfg.LEAGUE_ID,
        )
        result = pgl.get_data_frames()[0]
        if not result.empty:
            print(f"    Got {len(result)} rows via PlayerGameLogs (league-wide)")
            result["SEASON"] = season
            result["SEASON_TYPE"] = season_type
            _save_cache(result, cache_name)
            return result
    except Exception as e:
        print(f"    PlayerGameLogs league-wide endpoint failed: {e}")
        print(f"    Falling back to individual player pulls ...")

    # Fallback: individual player pulls
    result = _fetch_player_game_logs_via_individual(season, season_type)
    if not result.empty:
        result["SEASON"] = season
        result["SEASON_TYPE"] = season_type
        _save_cache(result, cache_name)

    return result


# ---------------------------------------------------------------------------
# Team game logs
# ---------------------------------------------------------------------------

def fetch_team_game_logs(season: str, season_type: str) -> pd.DataFrame:
    """Fetch team-level game logs for a season + season type."""
    tag = season_type.replace(" ", "")
    cache_name = f"team_gamelogs_{season}_{tag}"
    cached = _load_cache(cache_name)
    if cached is not None:
        return cached

    print(f"  Pulling team game logs: {season} {season_type} ...")
    _sleep()
    try:
        lgf = leaguegamefinder.LeagueGameFinder(
            season_nullable=season,
            season_type_nullable=season_type,
            league_id_nullable=cfg.LEAGUE_ID,
        )
        df = lgf.get_data_frames()[0]
    except Exception as e:
        print(f"    LeagueGameFinder failed: {e}")
        return pd.DataFrame()

    df["SEASON"] = season
    df["SEASON_TYPE"] = season_type
    _save_cache(df, cache_name)
    return df


# ---------------------------------------------------------------------------
# Team advanced stats (for defensive rating, pace)
# ---------------------------------------------------------------------------

def fetch_team_advanced_stats(season: str, season_type: str) -> pd.DataFrame:
    """Fetch team-level advanced stats (DEF_RATING, PACE, OFF_RATING)."""
    tag = season_type.replace(" ", "")
    cache_name = f"team_advanced_{season}_{tag}"
    cached = _load_cache(cache_name)
    if cached is not None:
        return cached

    print(f"  Pulling team advanced stats: {season} {season_type} ...")
    _sleep()
    try:
        ts = leaguedashteamstats.LeagueDashTeamStats(
            season=season,
            season_type_all_star=season_type,
            measure_type_detailed_defense="Advanced",
            league_id_nullable=cfg.LEAGUE_ID,
        )
        df = ts.get_data_frames()[0]
    except Exception as e:
        print(f"    LeagueDashTeamStats Advanced failed: {e}")
        return pd.DataFrame()

    df["SEASON"] = season
    df["SEASON_TYPE"] = season_type
    _save_cache(df, cache_name)
    return df


# ---------------------------------------------------------------------------
# Master pull
# ---------------------------------------------------------------------------

def pull_all_data() -> dict[str, pd.DataFrame]:
    """
    Pull all required data for training.
    Returns dict with keys: player_logs, team_logs, team_advanced.
    """
    player_frames = []
    team_frames = []
    team_adv_frames = []

    all_season_types = [
        (cfg.SEASONS_REGULAR, "Regular Season"),
        (cfg.SEASONS_PLAYOFF, "Playoffs"),
    ]

    for seasons, stype in all_season_types:
        for season in seasons:
            print(f"\n=== {season} {stype} ===")
            pl = fetch_player_game_logs(season, stype)
            if not pl.empty:
                player_frames.append(pl)

            tl = fetch_team_game_logs(season, stype)
            if not tl.empty:
                team_frames.append(tl)

            ta = fetch_team_advanced_stats(season, stype)
            if not ta.empty:
                team_adv_frames.append(ta)

    player_logs = pd.concat(player_frames, ignore_index=True) if player_frames else pd.DataFrame()
    team_logs = pd.concat(team_frames, ignore_index=True) if team_frames else pd.DataFrame()
    team_advanced = pd.concat(team_adv_frames, ignore_index=True) if team_adv_frames else pd.DataFrame()

    print(f"\nTotal player game log rows: {len(player_logs)}")
    print(f"Total team game log rows:   {len(team_logs)}")
    print(f"Total team advanced rows:   {len(team_advanced)}")

    return {
        "player_logs": player_logs,
        "team_logs": team_logs,
        "team_advanced": team_advanced,
    }


if __name__ == "__main__":
    pull_all_data()
