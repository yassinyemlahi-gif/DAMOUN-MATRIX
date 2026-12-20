from collections import defaultdict
from datetime import datetime, timezone

TARGET_LEAGUES = {
    "ES1", "ES2", "DE1", "DE2", "PT1", "PT2", "IT1", "IT2",
    "FR1", "FR2", "NL1", "NL2", "TR1", "TR2", "BE1", "BE2",
    "GR1", "GR2", "RO1", "RO2", "SC1", "SC2", "AU1", "AU2",
}

def build_fouls_drawn_matrix(players_stats: list[dict], today_fixtures: list[dict], min_minutes: int = 700):
    """
    players_stats: dicts with keys:
      player_id, name, team_id, team_name, league_code, minutes, fouls_drawn
    today_fixtures: dicts with keys:
      fixture_id, home_team_id, away_team_id, kickoff_utc, match_label
    """
    team_to_fixture = {}
    for fx in today_fixtures:
        team_to_fixture[fx["home_team_id"]] = fx
        team_to_fixture[fx["away_team_id"]] = fx

    eligible = []
    for p in players_stats:
        if p.get("league_code") not in TARGET_LEAGUES:
            continue
        minutes = p.get("minutes", 0)
        if minutes < min_minutes:
            continue
        fouls_drawn = p.get("fouls_drawn", 0)
        fp90 = (fouls_drawn / minutes) * 90.0
        eligible.append({**p, "fp90": round(fp90, 2)})

    # ترتيب تنازلي حسب معدل كسب الأخطاء لكل 90 دقيقة ثم المجموع
    eligible.sort(key=lambda x: (x["fp90"], x["fouls_drawn"]), reverse=True)

    # لاعب واحد فقط من كل فريق
    best_per_team = {}
    for p in eligible:
        tid = p["team_id"]
        if tid not in best_per_team:
            best_per_team[tid] = p

    top_10 = sorted(
        best_per_team.values(),
        key=lambda x: (x["fp90"], x["fouls_drawn"]),
        reverse=True,
    )[:10]

    applied_today = []
    for p in top_10:
        fx = team_to_fixture.get(p["team_id"])
        if fx:
            applied_today.append({
                "player": p["name"],
                "team": p["team_name"],
                "league": p["league_code"],
                "minutes": p["minutes"],
                "fouls_drawn": p["fouls_drawn"],
                "fp90": p["fp90"],
                "fixture": fx["match_label"],
                "kickoff_utc": fx["kickoff_utc"],
            })

    return top_10, applied_today
