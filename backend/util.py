"""
Computes win probabilities for each game based on the teams' records and the home team's record.
Uses a trained logistic regression model (ml/model.joblib) when available for in-progress games.

Structured output:
{
    "game_id": {
        "home_win_prob": 0.6,
        "away_win_prob": 0.4
    }
}
"""
import os
import re
import threading
import time
from collections import deque
from datetime import date, datetime
from pathlib import Path
from typing import Any
from dotenv import load_dotenv
load_dotenv()

import requests

ODDS_API_KEY = os.getenv("ODDS_API_KEY")

# ESPN WNBA TeamID -> abbreviation (for matching scoreboard teams).
# Note these are ESPN's WNBA ids, which are small integers unlike the NBA's
# 1610612xxx stats ids. GS/TOR/POR are the recent expansion franchises.
_WNBA_TEAM_ID_TO_ABBREV = {
    3: "DAL", 5: "IND", 6: "LA", 8: "MIN",
    9: "NY", 11: "PHX", 14: "SEA", 16: "WSH",
    17: "LV", 18: "CON", 19: "CHI", 20: "ATL",
    129689: "GS", 131935: "TOR", 132052: "POR",
}

_ESPN_STANDINGS_URL = "https://site.api.espn.com/apis/v2/sports/basketball/wnba/standings"
_ESPN_STANDINGS_TIMEOUT = 10
_ESPN_STANDINGS_RETRIES = 3
_STANDINGS_CACHE: list[dict[str, Any]] | None = None
_STANDINGS_CACHE_AT: datetime | None = None
import pandas as pd

_ML_MODEL_PATH = Path(__file__).resolve().parent / "pred_models" / "wp_lr.joblib"
_wp_model = None
_wp_model_load_attempted = False

def _load_wp_model():
    """Load the win-probability model once; returns None when unavailable or unloadable."""
    global _wp_model, _wp_model_load_attempted
    if _wp_model is not None:
        return _wp_model
    if _wp_model_load_attempted:
        return None
    _wp_model_load_attempted = True
    if not _ML_MODEL_PATH.is_file():
        print(f"WP model not found at {_ML_MODEL_PATH}; using fallback probabilities.")
        return None
    try:
        import joblib
        _wp_model = joblib.load(_ML_MODEL_PATH)
        return _wp_model
    except Exception as e:
        print(f"WP model load failed ({_ML_MODEL_PATH}): {e}. Using fallback probabilities.")
        return None

# WNBA: 4 x 10-minute quarters (40-minute regulation), 5-minute overtime.
_SEC_PER_QUARTER = 600
_SEC_TOTAL_REGULATION = 2400
_SEC_OT = 300

def parse_status(status: str) -> tuple[int | None, int | None]:
    """
    Extract (period, seconds_remaining) from status string.
    Format: "{clock} - {period}" e.g. "40.2 - 4th", "1:23 - 4th", "7:07 - 3rd"
    Period: 1-4 for quarters, 5=OT, 6=2OT, etc. Seconds: remaining in entire game.
    """
    if not status or "Final" in status:
        return 4, 0
    if "Pregame" in status or "Scheduled" in status:
        return 1, _SEC_TOTAL_REGULATION
    if "Halftime" in status:
        return 2, _SEC_TOTAL_REGULATION // 2  # 1200
    if "Overtime" in status:
        return 5, _SEC_OT
    if "End of 1st" in status:
        return 2, _SEC_PER_QUARTER * 3
    if "End of 2nd" in status:
        return 3, _SEC_PER_QUARTER * 2
    if "End of 3rd" in status:
        return 4, _SEC_PER_QUARTER
    if "End of 4th" in status:
        return 4, 0

    match = re.match(r"(.+?)\s*-\s*(.+)", status.strip())
    if not match:
        return None, None

    clock_str, period_str = match.group(1).strip(), match.group(2).strip()

    # if game hasn't started yet, return period and seconds remaining for full game
    if re.search(r"\d{1,2}:\d{2}\s*(AM|PM)?", period_str, re.I):
        return 1, _SEC_TOTAL_REGULATION

    period_str_lower = period_str.lower()
    if period_str_lower in ("1st", "1"):
        period = 1
    elif period_str_lower in ("2nd", "2"):
        period = 2
    elif period_str_lower in ("3rd", "3"):
        period = 3
    elif period_str_lower in ("4th", "4"):
        period = 4
    else:
        ot_match = re.match(r"(\d*)ot", period_str_lower)
        if ot_match:
            period = 4 + int(ot_match.group(1) or 1)
        else:
            return None, None

    if ":" in clock_str:
        parts = clock_str.split(":")
        try:
            mins, secs = int(parts[0]), int(float(parts[1]) if parts[1] else 0)
            sec_left_in_q = mins * 60 + secs
        except (ValueError, IndexError):
            return None, None
    else:
        try:
            sec_left_in_q = int(float(clock_str))
        except ValueError:
            return None, None

    if period <= 4:
        full_quarters_left = 4 - period
        seconds_remaining = sec_left_in_q + full_quarters_left * _SEC_PER_QUARTER
        return period, seconds_remaining
    else:
        return period, sec_left_in_q

def calculate(
    home_score: int,
    away_score: int,
    home_wins: int,
    home_losses: int,
    away_wins: int,
    away_losses: int,
    home_l10_wins: int,
    away_l10_wins: int,
    status: str,
) -> tuple[float, float]:
    # Check if game hasn't started yet - use pregame defaults
    if "EST" in status or "ET" in status or status in ("Pregame", "Scheduled"):
        home_score = 0
        away_score = 0
        period = 1
        seconds_remaining = _SEC_TOTAL_REGULATION  # 40 minutes = 2400 seconds
        point_diff = 0
    elif status and "final" in status.lower():
        home_win_prob = 0.0 if home_score < away_score else 100.0
        away_win_prob = 100.0 - home_win_prob
        return home_win_prob, away_win_prob

    model = _load_wp_model()
    if model is not None:
        _, seconds_remaining = parse_status(status)
        if seconds_remaining is None:
            print("Invalid status")
            return 0, 0
        FEATURE_COLS = ["SECONDS_REMAINING", "HOME_SCORE", "AWAY_SCORE", "HOME_WINS", "HOME_LOSSES", "AWAY_WINS", "AWAY_LOSSES", "HOME_L10_WINS", "AWAY_L10_WINS"]
        X = pd.DataFrame(
            [[seconds_remaining, home_score, away_score, home_wins, home_losses, away_wins, away_losses, home_l10_wins, away_l10_wins]],
            columns=FEATURE_COLS,
        )

        # for xgboost, xgboost_calibrated, random_forest, lr
        if hasattr(model, "predict_proba"):
            proba = model.predict_proba(X)[0]
        # neural network
        else:
            p = float(model.predict(X, verbose=0).ravel()[0])
            proba = (1 - p, p)
        home_win_prob = float(100 * proba[1])
        away_win_prob = float(100 - home_win_prob)
        return home_win_prob, away_win_prob

    print("No model found")
    return 50.0, 50.0  # Only fallback when model is completely missing

def compute_win_probabilities(games: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    result = {}
    for game in games:
        game_id = str(game["game_id"])  # normalize so merge_gp lookups work
        home_score = game["home_score"]
        away_score = game["away_score"]
        status = game["status"]
        home_wins = game["home_wins"]
        home_losses = game["home_losses"]
        away_wins = game["away_wins"]
        away_losses = game["away_losses"]
        home_l10_wins = game.get("home_l10_wins", 0)
        away_l10_wins = game.get("away_l10_wins", 0)

        home_win_prob, away_win_prob = calculate(
            home_score, away_score,
            home_wins, home_losses, away_wins, away_losses,
            home_l10_wins, away_l10_wins,
            status,
        )
        result[game_id] = {
            "home_win_prob": float(home_win_prob),
            "away_win_prob": float(away_win_prob),
        }
    return result


def _get_stat(stats: list, name: str) -> str | None:
    """Get displayValue for a stat by name."""
    for s in stats or []:
        if s.get("name") == name:
            return s.get("displayValue")
    return None


def _get_leader(leaders: list, stat: str) -> tuple[str | None, str | None]:
    """Get (name, value) for points/rebounds/assists leader. Value is displayValue string."""
    for entry in leaders or []:
        if entry.get("name") == stat and entry.get("leaders"):
            leader = entry["leaders"][0]
            name = leader.get("athlete", {}).get("fullName")
            val = leader.get("displayValue")
            return name, val
    return None, None


def _quarters_from_linescores(linescores: list) -> tuple[Any, Any, Any, Any]:
    """Extract Q1-Q4 from linescores. Returns (q1, q2, q3, q4) with 0 for missing."""
    by_period = {p.get("period"): p.get("value") for p in (linescores or []) if p.get("period") <= 4}
    return (
        by_period.get(1),
        by_period.get(2),
        by_period.get(3),
        by_period.get(4),
    )


def parse_game_data(event: dict[str, Any]) -> dict[str, Any] | None:
    """
    Parse game data from ESPN scoreboard API event.
    Returns dictionary with team names, scores, points per quarter, status, team leaders, abbreviations, records.
    """
    comps = event.get("competitions") or []
    if not comps:
        return None
    comp = comps[0]
    competitors = comp.get("competitors") or []
    home = next((c for c in competitors if c.get("homeAway") == "home"), None)
    away = next((c for c in competitors if c.get("homeAway") == "away"), None)
    if not home or not away:
        return None

    status_obj = comp.get("status") or {}
    status = status_obj.get("type", {}).get("shortDetail") or status_obj.get("type", {}).get("description") or ""

    def _parse_records(records: list) -> tuple[int, int]:
        rec = next((r for r in (records or []) if r.get("name") == "overall" or r.get("type") == "total"), None)
        summary = (rec or {}).get("summary", "") or ""
        parts = summary.split("-")
        if len(parts) != 2:
            return 0, 0
        try:
            return int(parts[0].strip()), int(parts[1].strip())
        except ValueError:
            return 0, 0

    def _team(c: dict) -> dict:
        t = c.get("team") or {}
        stats_list = c.get("statistics") or c.get("stats") or []
        leaders = c.get("leaders") or []
        wins, losses = _parse_records(c.get("records"))
        pts_name, pts_val = _get_leader(leaders, "points")
        reb_name, reb_val = _get_leader(leaders, "rebounds")
        ast_name, ast_val = _get_leader(leaders, "assists")
        q1, q2, q3, q4 = _quarters_from_linescores(c.get("linescores"))
        return {
            "team_name": t.get("shortDisplayName") or t.get("name", ""),
            "city": t.get("location", ""),
            "abbreviation": t.get("abbreviation", ""),
            "wins": wins,
            "losses": losses,
            "score": int(c.get("score", 0) or 0),
            "q1": q1, "q2": q2, "q3": q3, "q4": q4,
            "reb": _get_stat(stats_list, "rebounds"),
            "ast": _get_stat(stats_list, "assists"),
            "fga": _get_stat(stats_list, "fieldGoalsAttempted"),
            "fgm": _get_stat(stats_list, "fieldGoalsMade"),
            "fta": _get_stat(stats_list, "freeThrowsAttempted"),
            "ftm": _get_stat(stats_list, "freeThrowsMade"),
            "points": _get_stat(stats_list, "points"),
            "three_pa": _get_stat(stats_list, "threePointFieldGoalsAttempted"),
            "three_pm": _get_stat(stats_list, "threePointFieldGoalsMade"),
            "leader_pts_name": pts_name, "leader_pts_val": pts_val,
            "leader_reb_name": reb_name, "leader_reb_val": reb_val,
            "leader_ast_name": ast_name, "leader_ast_val": ast_val,
        }

    h, a = _team(home), _team(away)

    def _team_slice(team: dict, prefix: str) -> dict:
        return {
            f"{prefix}_team": team["team_name"],
            f"{prefix}_city": team["city"],
            f"{prefix}_abbreviation": team["abbreviation"],
            f"{prefix}_wins": team["wins"],
            f"{prefix}_losses": team["losses"],
            f"{prefix}_score": team["score"],
            f"{prefix}_q1": team["q1"], f"{prefix}_q2": team["q2"],
            f"{prefix}_q3": team["q3"], f"{prefix}_q4": team["q4"],
            f"{prefix}_leader_pts_name": team["leader_pts_name"],
            f"{prefix}_leader_pts_val": team["leader_pts_val"],
            f"{prefix}_leader_reb_name": team["leader_reb_name"],
            f"{prefix}_leader_reb_val": team["leader_reb_val"],
            f"{prefix}_leader_ast_name": team["leader_ast_name"],
            f"{prefix}_leader_ast_val": team["leader_ast_val"],
            f"{prefix}_reb": team.get("reb"),
            f"{prefix}_ast": team.get("ast"),
            f"{prefix}_fga": team.get("fga"),
            f"{prefix}_fgm": team.get("fgm"),
            f"{prefix}_fta": team.get("fta"),
            f"{prefix}_ftm": team.get("ftm"),
            f"{prefix}_points": team.get("points"),
            f"{prefix}_3pa": team.get("three_pa"),
            f"{prefix}_3pm": team.get("three_pm"),
        }

    return {
        "game_id": event.get("id", ""),
        "status": status,
        **_team_slice(h, "home"),
        **_team_slice(a, "away"),
    }

def merge_gp(g: list[dict[str, Any]], p: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    """
    Appends home_win_prob and away_win_prob to each game in the list.
    """
    result = []
    for game in g:
        game_id = game["game_id"]
        row = {**game, "home_win_prob": None, "away_win_prob": None}
        key = game_id if game_id in p else (str(game_id) if str(game_id) in p else None)
        if key is not None:
            row["home_win_prob"] = p[key]["home_win_prob"]
            row["away_win_prob"] = p[key]["away_win_prob"]
        result.append(row)
    return result


def parse_dashboard_game_data(event: dict[str, Any]) -> dict[str, Any] | None:
    """
    Parse lightweight game data for dashboard display.
    Returns only: game_id, status, team names, abbreviations, records, scores.
    This is a minimal subset compared to parse_game_data().
    """
    comps = event.get("competitions") or []
    if not comps:
        return None
    comp = comps[0]
    competitors = comp.get("competitors") or []
    home = next((c for c in competitors if c.get("homeAway") == "home"), None)
    away = next((c for c in competitors if c.get("homeAway") == "away"), None)
    if not home or not away:
        return None

    status_obj = comp.get("status") or {}
    status = status_obj.get("type", {}).get("shortDetail") or status_obj.get("type", {}).get("description") or ""

    def _parse_records(records: list) -> tuple[int, int]:
        rec = next((r for r in (records or []) if r.get("name") == "overall" or r.get("type") == "total"), None)
        summary = (rec or {}).get("summary", "") or ""
        parts = summary.split("-")
        if len(parts) != 2:
            return 0, 0
        try:
            return int(parts[0].strip()), int(parts[1].strip())
        except ValueError:
            return 0, 0

    def _team_dashboard(c: dict) -> dict:
        t = c.get("team") or {}
        wins, losses = _parse_records(c.get("records"))
        return {
            "team_name": t.get("shortDisplayName") or t.get("name", ""),
            "city": t.get("location", ""),
            "abbreviation": t.get("abbreviation", ""),
            "wins": wins,
            "losses": losses,
            "score": int(c.get("score", 0) or 0),
        }

    h, a = _team_dashboard(home), _team_dashboard(away)

    return {
        "game_id": event.get("id", ""),
        "status": status,
        "home_team": h["team_name"],
        "home_city": h["city"],
        "home_abbreviation": h["abbreviation"],
        "home_wins": h["wins"],
        "home_losses": h["losses"],
        "home_score": h["score"],
        "away_team": a["team_name"],
        "away_city": a["city"],
        "away_abbreviation": a["abbreviation"],
        "away_wins": a["wins"],
        "away_losses": a["losses"],
        "away_score": a["score"],
    }

# ── Salary-based starting lineups ─────────────────────────────────────
# ESPN roster API team slug mapping (abbreviation -> ESPN team slug used in URL)
_ESPN_TEAM_SLUGS: dict[str, str] = {
    "ATL": "atl", "BOS": "bos", "BKN": "bkn", "CHA": "cha",
    "CHI": "chi", "CLE": "cle", "DAL": "dal", "DEN": "den",
    "DET": "det", "GSW": "gs",  "HOU": "hou", "IND": "ind",
    "LAC": "lac", "LAL": "lal", "MEM": "mem", "MIA": "mia",
    "MIL": "mil", "MIN": "min", "NOP": "no",  "NYK": "ny",
    "OKC": "okc", "ORL": "orl", "PHI": "phi", "PHX": "phx",
    "POR": "por", "SAC": "sac", "SAS": "sa",  "TOR": "tor",
    "UTA": "utah", "WAS": "wsh",
}

# Cache for team rosters to avoid repeated API calls within a short window
_ROSTER_CACHE: dict[str, list[dict[str, Any]]] = {}
_ROSTER_CACHE_AT: dict[str, datetime] = {}
_ROSTER_CACHE_TTL = 3600  # 1 hour


def _fetch_team_roster(team_abbreviation: str) -> list[dict[str, Any]]:
    """
    Fetch the full roster for an NBA team from the ESPN API.

    Uses ``https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/teams/{slug}/roster``
    and extracts each active player's name, position abbreviation, salary,
    and player ID.

    Results are cached for 1 hour per team to reduce API calls.

    Args:
        team_abbreviation: Three-letter team abbreviation (e.g. ``"BOS"``).

    Returns:
        List of player dicts with keys: ``name``, ``position``, ``salary``,
        ``player_id``, ``jersey``.  Sorted by salary descending.
    """
    now = datetime.utcnow()

    # Check cache
    if team_abbreviation in _ROSTER_CACHE and team_abbreviation in _ROSTER_CACHE_AT:
        age = (now - _ROSTER_CACHE_AT[team_abbreviation]).total_seconds()
        if age < _ROSTER_CACHE_TTL:
            return _ROSTER_CACHE[team_abbreviation]

    slug = _ESPN_TEAM_SLUGS.get(team_abbreviation, team_abbreviation.lower())
    url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/teams/{slug}/roster"

    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        print(f"[_fetch_team_roster] Failed to fetch roster for {team_abbreviation}: {e}")
        return _ROSTER_CACHE.get(team_abbreviation, [])

    athletes = data.get("athletes", [])
    roster: list[dict[str, Any]] = []

    for athlete in athletes:
        # Only include active players
        status = athlete.get("status", {})
        if status.get("type", "").lower() != "active":
            continue

        # Skip injured players (marked as "Out")
        injuries = athlete.get("injuries", [])
        is_out = any(
            inj.get("status", "").lower() == "out"
            for inj in injuries
        )
        if is_out:
            continue

        position = athlete.get("position", {})
        contract = athlete.get("contract", {})
        salary = contract.get("salary", 0) or 0

        roster.append({
            "name": athlete.get("displayName", "Unknown"),
            "position": position.get("abbreviation", ""),
            "salary": salary,
            "player_id": str(athlete.get("id", "")),
            "espn_player_id": str(athlete.get("id", "")),
            "jersey": athlete.get("jersey", ""),
        })

    # Sort by salary descending
    roster.sort(key=lambda p: p["salary"], reverse=True)

    # Update cache
    _ROSTER_CACHE[team_abbreviation] = roster
    _ROSTER_CACHE_AT[team_abbreviation] = now

    return roster


def _pick_starters_by_minutes(
    roster: list[dict[str, Any]],
    team_abbrev: str,
) -> list[dict[str, Any]]:
    """
    Select a projected starting five by season minutes per game.

    This is the preferred fallback for the WNBA. ESPN publishes no contract
    data for the league, so every player comes back with salary 0 and
    ``_pick_starters_by_salary`` degrades into "alphabetical by position"
    (ESPN returns rosters alphabetically) -- which reliably drops stars.

    Minutes per game come from stats.nba.com and are matched back onto the
    ESPN roster by normalized name, so the returned dicts keep the ESPN ids
    the rest of the lineup pipeline needs.

    Returns [] when fewer than 5 players can be matched, so the caller can
    fall back to the salary heuristic.
    """
    if not roster or not team_abbrev:
        return []

    try:
        from services.live_props.season_stats import (
            current_wnba_season_key,
            get_team_top_mpg_players,
        )

        top = get_team_top_mpg_players(current_wnba_season_key(), team_abbrev, limit=8)
    except Exception as e:
        print(f"[_pick_starters_by_minutes] season lookup failed team={team_abbrev}: {e}")
        return []

    if not top:
        return []

    def _norm(name: str) -> str:
        return re.sub(r"[^a-z0-9]", "", str(name or "").lower())

    by_norm_name = {_norm(p.get("name")): p for p in roster}

    starters: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for entry in top:
        if len(starters) >= 5:
            break
        match = by_norm_name.get(_norm(entry.get("player_name")))
        if match is None or match["player_id"] in used_ids:
            continue
        starters.append(match)
        used_ids.add(match["player_id"])

    return starters if len(starters) >= 5 else []


def _pick_starters_by_salary(roster: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Select a starting five from a roster based on highest salary per position.

    NBA standard starting lineup: 2 Guards (G), 2 Forwards (F), 1 Center (C).
    For each position bucket, the highest-paid available (active, not injured)
    players are selected.  If a position bucket can't be filled, the next
    highest-paid remaining player is chosen regardless of position.

    Args:
        roster: List of player dicts (as returned by ``_fetch_team_roster``),
                sorted by salary descending.

    Returns:
        List of up to 5 player dicts representing the projected starters,
        each with keys: ``name``, ``position``, ``salary``, ``player_id``,
        ``jersey``.
    """
    # Prefer players with known positive salary; ESPN can return 0 for missing contract data.
    # Only fall back to zero-salary players if a team has fewer than 5 positive-salary players.
    positive_salary = [p for p in roster if float(p.get("salary") or 0) > 0]
    candidate_pool = positive_salary if len(positive_salary) >= 5 else list(roster)

    # Position buckets: how many starters we need per position group
    needs = {"G": 2, "F": 2, "C": 1}
    starters: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    # First pass: fill each position bucket with highest-paid players
    for pos, count in needs.items():
        candidates = [
            p for p in candidate_pool
            if p["position"] == pos and p["player_id"] not in used_ids
        ]
        for player in candidates[:count]:
            starters.append(player)
            used_ids.add(player["player_id"])

    # Second pass: if we have fewer than 5, fill with highest-paid remaining
    if len(starters) < 5:
        remaining = [p for p in candidate_pool if p["player_id"] not in used_ids]
        for player in remaining:
            if len(starters) >= 5:
                break
            starters.append(player)
            used_ids.add(player["player_id"])

    return starters


def fetch_salary_based_lineups(game_date: str) -> dict[str, Any]:
    """
    Build hybrid starting lineups using ESPN posted starters with salary-based fallback.

    Workflow:
        1. Fetch the ESPN scoreboard for ``game_date`` to discover games.
        2. For each game, fetch ESPN summary and extract posted starters when available.
        3. For teams missing posted starters, fallback to salary-based projected starters.

    Args:
        game_date: Date string in ``YYYYMMDD`` format (e.g. ``"20260307"``).

    Returns:
            {
                "date": "20260307",
                "lineup_status": "confirmed" | "projected",
                "method": "salary_based",
                "games": [
                    {
                        "game_id": "...",
                        "home_team": {
                            "team_name": "...",
                            "team_abbreviation": "...",
                            "starters": [ { "name", "position", "salary",
                                            "player_id", "espn_player_id", "jersey" }, ... ]
                        },
                        "away_team": { ... }
                    },
                    ...
                ],
                "total_games": int,
            }
    """
    _ESPN_SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/scoreboard"
    _ESPN_SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/summary"
    _TIMEOUT = 10

    # 1. Discover games for the requested date
    try:
        resp = requests.get(_ESPN_SCOREBOARD_URL, params={"dates": game_date}, timeout=_TIMEOUT)
        resp.raise_for_status()
        events = resp.json().get("events", [])
    except Exception as e:
        print(f"[fetch_salary_based_lineups] scoreboard fetch failed: {e}")
        return {
            "date": game_date,
            "lineup_status": "error",
            "method": "salary_based",
            "message": f"Failed to fetch scoreboard: {e}",
            "games": [],
            "total_games": 0,
        }

    if not events:
        return {
            "date": game_date,
            "lineup_status": "not_available",
            "method": "salary_based",
            "message": "No games found for this date.",
            "games": [],
            "total_games": 0,
        }

    # 2. For each game, try posted starters, then fallback per team
    games: list[dict[str, Any]] = []
    any_posted_starters = False

    for event in events:
        game_id = event.get("id", "")
        competition = (event.get("competitions") or [{}])[0]

        team_map: dict[str, dict[str, Any]] = {}
        posted_starters_by_side: dict[str, list[dict[str, Any]]] = {}

        for competitor in competition.get("competitors", []):
            side = competitor.get("homeAway", "")  # "home" or "away"
            team = competitor.get("team", {})
            team_name = team.get("displayName", "")
            team_abbrev = team.get("abbreviation", "")
            team_map[side] = {
                "team_name": team_name,
                "team_abbreviation": team_abbrev,
            }
            posted_starters_by_side[side] = []

        try:
            summary_resp = requests.get(
                _ESPN_SUMMARY_URL,
                params={"event": game_id},
                timeout=_TIMEOUT,
            )
            summary_resp.raise_for_status()
            summary = summary_resp.json()
            boxscore_players = summary.get("boxscore", {}).get("players", [])

            side_by_abbrev: dict[str, str] = {}
            for side, info in team_map.items():
                side_by_abbrev[info.get("team_abbreviation", "")] = side

            for player_group in boxscore_players:
                group_team = player_group.get("team", {})
                abbrev = group_team.get("abbreviation", "")
                side = side_by_abbrev.get(abbrev)
                if side is None:
                    continue

                seen_ids: set[str] = set()
                for stat_group in player_group.get("statistics") or []:
                    athletes = stat_group.get("athletes") or []
                    for athlete_row in athletes:
                        if not athlete_row.get("starter"):
                            continue
                        athlete = athlete_row.get("athlete", {})
                        player_id = str(athlete.get("id", ""))
                        if not player_id or player_id in seen_ids:
                            continue
                        position = athlete.get("position", {})
                        posted_starters_by_side[side].append(
                            {
                                "name": athlete.get("displayName", "Unknown"),
                                "position": position.get("abbreviation", ""),
                                "player_id": player_id,
                                "espn_player_id": player_id,
                            }
                        )
                        seen_ids.add(player_id)
                        if len(posted_starters_by_side[side]) >= 5:
                            break
                    if len(posted_starters_by_side[side]) >= 5:
                        break
        except Exception as e:
            print(f"[fetch_salary_based_lineups] summary fetch failed for game {game_id}: {e}")

        game_entry: dict[str, Any] = {"game_id": game_id}
        for side in ("home", "away"):
            info = team_map.get(side, {})
            starters = posted_starters_by_side.get(side, [])
            using_fallback = len(starters) == 0

            if not using_fallback:
                any_posted_starters = True
                formatted_starters = starters
            else:
                team_abbrev = info.get("team_abbreviation", "")
                roster = _fetch_team_roster(team_abbrev)
                # Minutes-per-game first; salary is only meaningful for leagues
                # where ESPN publishes contract data (it does not for the WNBA).
                salary_starters = _pick_starters_by_minutes(roster, team_abbrev)
                fallback_method = "minutes"
                if not salary_starters:
                    salary_starters = _pick_starters_by_salary(roster)
                    fallback_method = "salary"
                print(
                    f"[fetch_salary_based_lineups] fallback={fallback_method} side={side} "
                    f"game_id={game_id} team={team_abbrev} starters={len(salary_starters)}"
                )
                formatted_starters = [
                    {
                        "name": p["name"],
                        "position": p["position"],
                        "salary": p["salary"],
                        "player_id": p["player_id"],
                        "espn_player_id": p.get("espn_player_id") or p["player_id"],
                        "jersey": p["jersey"],
                    }
                    for p in salary_starters
                ]

            side_key = "home_team" if side == "home" else "away_team"
            game_entry[side_key] = {
                "team_name": info.get("team_name", ""),
                "team_abbreviation": info.get("team_abbreviation", ""),
                "starters": formatted_starters,
            }

        games.append(game_entry)

    return {
        "date": game_date,
        "lineup_status": "confirmed" if any_posted_starters else "projected",
        "method": "salary_based",
        "message": (
            "Lineups include ESPN-posted starters when available; missing teams fallback to "
            "salary-based projected starters."
        ),
        "games": games,
        "total_games": len(games),
    }


def fetch_espn_lineups(game_date: str) -> dict[str, Any]:
    """
    Backward-compatible alias for callers that still reference the prior lineup API name.
    """
    return fetch_salary_based_lineups(game_date)

# deque to keep track of timestamps of the last 10 requests
_SPORTSGAMEODDS_REQUEST_TIMES: deque[float] = deque(maxlen=10)
_SPORTSGAMEODDS_LOCK = threading.Lock()


def _wait_sportsgameodds_rate_limit() -> None:
    """
    Wait for the SportsGameOdds rate limit to be available.
    """
    while True:
        with _SPORTSGAMEODDS_LOCK:
            now = time.monotonic()
            if len(_SPORTSGAMEODDS_REQUEST_TIMES) < 10:
                break
            oldest = _SPORTSGAMEODDS_REQUEST_TIMES[0]
            if now - oldest >= 65:
                _SPORTSGAMEODDS_REQUEST_TIMES.popleft()
                break
            sleep_duration = 65 - (now - oldest)
        time.sleep(sleep_duration)


def _record_sportsgameodds_request() -> None:
    """
    Record a request to the SportsGameOdds API.
    """
    with _SPORTSGAMEODDS_LOCK:
        _SPORTSGAMEODDS_REQUEST_TIMES.append(time.monotonic())


def get_player_props(player_name: str) -> dict[str, Any]:
    """
    Get player props from SportsGameOdds API.
    Retrieves points, rebounds, and assist O/U lines for a given player for different betting platforms.
    Uses a single request for all three stats.
    https://api.sportsgameodds.com/v2/events?apiKey=API_KEY_HERE&leagueID=WNBA&oddsAvailable=true&oddIDs=...

    Args:
        player_name: The name of the player to get props for.
    """
    player_name = player_name.replace("-", "")
    player_entity_id = "_".join(player_name.split(" ")).upper() + "_1_NBA"
    odd_ids = (
        f"points-{player_entity_id}-game-ou-over,points-{player_entity_id}-game-ou-under,"
        f"rebounds-{player_entity_id}-game-ou-over,rebounds-{player_entity_id}-game-ou-under,"
        f"assists-{player_entity_id}-game-ou-over,assists-{player_entity_id}-game-ou-under"
    )
    url = f"https://api.sportsgameodds.com/v2/events?apiKey={ODDS_API_KEY}&leagueID=WNBA&oddsAvailable=true&oddIDs={odd_ids}"

    try:
        _wait_sportsgameodds_rate_limit()
        response = requests.get(url)
        _record_sportsgameodds_request()
        data = response.json()
        odds = data["data"][0]["odds"]
    except Exception as e:
        print(f"[get_player_props] failed to get odds for {player_name}: {e}")
        return {}

    def get_prop_odds(prop_json: dict) -> dict[str, Any]:
        ret = {}
        for bookmaker, o in prop_json.items():
            ret[bookmaker] = {
                "odds": o["odds"],
                "line": o["overUnder"],
            }
        return ret

    payload = {}
    for stat in ["points", "rebounds", "assists"]:
        over_key = f"{stat}-{player_entity_id}-game-ou-over"
        under_key = f"{stat}-{player_entity_id}-game-ou-under"
        if over_key not in odds or under_key not in odds:
            continue
        payload[stat] = {
            "over": get_prop_odds(odds[over_key]["byBookmaker"]),
            "under": get_prop_odds(odds[under_key]["byBookmaker"]),
        }
    return payload


# --- Standings and games helpers (used by main.py routes) ---

def _parse_l10(l10_str: str) -> tuple[int, int]:
    """Parse L10 string like '7-3' or '4-6' into (wins, losses). Returns (0, 0) on failure."""
    if not l10_str or "-" not in l10_str:
        return 0, 0
    parts = l10_str.strip().split("-")
    if len(parts) != 2:
        return 0, 0
    try:
        return int(parts[0].strip()), int(parts[1].strip())
    except ValueError:
        return 0, 0


def _current_nba_season() -> str:
    """e.g. Oct 2025 -> '2025-26'; July 2025 -> '2025-26'."""
    today = date.today()
    year = today.year
    if today.month >= 10:
        return f"{year}-{str(year + 1)[-2:]}"
    return f"{year - 1}-{str(year)[-2:]}"


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _format_streak(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if " " in s:
        return s
    if len(s) >= 2 and s[0] in ("W", "L") and s[1:].isdigit():
        return f"{s[0]} {s[1:]}"
    return s


def _normalize_espn_entries(entries: list[dict[str, Any]], conference: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries, start=1):
        team = entry.get("team") or {}
        stats = entry.get("stats") or []
        stats_map: dict[str, Any] = {}
        for stat in stats:
            key = stat.get("name") or stat.get("abbreviation")
            if not key:
                continue
            stats_map[key] = stat.get("displayValue") if stat.get("displayValue") is not None else stat.get("value")

        wins = _to_int(stats_map.get("wins"))
        losses = _to_int(stats_map.get("losses"))
        rank = _to_int(stats_map.get("playoffSeed"), default=idx)

        out.append(
            {
                "team_id": _to_int(team.get("id")),
                "team_city": team.get("location") or team.get("name") or "",
                "team_name": team.get("name") or team.get("displayName") or "",
                "team_abbreviation": team.get("abbreviation") or "",
                "conference": conference,
                "rank": rank,
                "record": stats_map.get("summary") or f"{wins}-{losses}",
                "win_pct": _to_float(stats_map.get("winPercent")),
                "team_L10": stats_map.get("Last Ten Games") or "",
                "curr_streak": _format_streak(str(stats_map.get("streak") or "")),
            }
        )
    out.sort(key=lambda team: team.get("rank", 999))
    return out


def fetch_standings_from_espn() -> list[dict[str, Any]]:
    """
    Fetch league standings from ESPN. Returns [{"east_standings": [...], "west_standings": [...]}].
    Uses cache on upstream failure. Raises Exception on final failure (caller may map to HTTPException).
    """
    global _STANDINGS_CACHE, _STANDINGS_CACHE_AT

    last_error: Exception | None = None
    for attempt in range(1, _ESPN_STANDINGS_RETRIES + 1):
        try:
            resp = requests.get(_ESPN_STANDINGS_URL, timeout=_ESPN_STANDINGS_TIMEOUT)
            resp.raise_for_status()
            raw = resp.json()

            east: list[dict[str, Any]] = []
            west: list[dict[str, Any]] = []

            for child in raw.get("children") or []:
                # ESPN's WNBA feed abbreviates conferences as "E"/"W" while the
                # full name is "Eastern Conference", so prefer the name and fall
                # back to an exact single-letter abbreviation match.
                conf_name = (child.get("name") or "").lower()
                conf_abbrev = (child.get("abbreviation") or "").lower()
                standings_block = child.get("standings") or {}
                entries = standings_block.get("entries") or child.get("entries") or []
                if "east" in conf_name or conf_abbrev == "e":
                    east = _normalize_espn_entries(entries, "East")
                elif "west" in conf_name or conf_abbrev == "w":
                    west = _normalize_espn_entries(entries, "West")

            if not east and not west:
                raise ValueError("ESPN standings payload missing east/west entries")

            result = [{"east_standings": east, "west_standings": west}]
            _STANDINGS_CACHE = result
            _STANDINGS_CACHE_AT = datetime.utcnow()
            return result
        except Exception as e:
            last_error = e
            print(f"ESPN standings fetch failed (attempt {attempt}/{_ESPN_STANDINGS_RETRIES}): {e}")
            if attempt < _ESPN_STANDINGS_RETRIES:
                time.sleep(attempt)

    if _STANDINGS_CACHE is not None:
        cache_age = "unknown"
        if _STANDINGS_CACHE_AT is not None:
            cache_age = f"{int((datetime.utcnow() - _STANDINGS_CACHE_AT).total_seconds())}s"
        print(f"Serving cached standings after upstream failure (cache age: {cache_age}).")
        return _STANDINGS_CACHE

    raise Exception(f"Failed to fetch standings from ESPN: {last_error}")


def _l10_by_abbrev_from_espn_standings() -> dict[str, tuple[int, int]]:
    """
    Build mapping abbreviation -> (l10_wins, l10_losses) from fetch_standings_from_espn().
    Uses team_id from standings + _WNBA_TEAM_ID_TO_ABBREV.
    """
    abbrev_to_l10: dict[str, tuple[int, int]] = {}
    data = fetch_standings_from_espn()
    block = data[0] if data else {}
    east = block.get("east_standings") or []
    west = block.get("west_standings") or []
    for entry in east + west:
        team_id = entry.get("team_id")
        l10_str = (entry.get("team_L10") or "").strip()
        w, l = _parse_l10(l10_str)
        abbrev = _WNBA_TEAM_ID_TO_ABBREV.get(team_id)
        if abbrev:
            abbrev_to_l10[abbrev] = (w, l)
    return abbrev_to_l10


def fetch_full_game_stats() -> list[dict[str, Any]]:
    """
    Fetch full game data from ESPN API with all stats.
    Used by /api/games/stats endpoint for detailed statistics.
    """
    url = "https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/scoreboard"
    resp = requests.get(url, timeout=10)
    resp.raise_for_status()
    raw = resp.json()
    events = raw.get("events", [])
    result = []
    l10_by_abbrev = _l10_by_abbrev_from_espn_standings() # switched to ESPN to avoid slow game details load time
    for event in events:
        payload = parse_game_data(event)
        if payload:
            home_abbrev = payload.get("home_abbreviation", "") or ""
            away_abbrev = payload.get("away_abbreviation", "") or ""
            h_w, h_l = l10_by_abbrev.get(home_abbrev, (0, 0))
            a_w, a_l = l10_by_abbrev.get(away_abbrev, (0, 0))
            payload["home_l10_wins"] = h_w
            payload["away_l10_wins"] = a_w
            result.append(payload)
    return result


def fetch_dashboard_games(game_date: str | None = None) -> list[dict[str, Any]]:
    """
    Fetch lightweight game data from ESPN API for dashboard display.
    Returns only: game_id, status, team names/abbr, records, scores.
    If game_date is provided (YYYY-MM-DD or YYYYMMDD), requests that date so
    today and future dates show the correct day's schedule.
    """
    url = "https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/scoreboard"
    if game_date:
        d = game_date.replace("-", "")[:8]
        if len(d) == 8:
            url = f"{url}?dates={d}"
    resp = requests.get(url, timeout=10)
    resp.raise_for_status()
    raw = resp.json()
    events = raw.get("events", [])
    result = []
    for event in events:
        payload = parse_dashboard_game_data(event)
        if payload:
            result.append(payload)
    return result
