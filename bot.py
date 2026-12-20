import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

API_KEY = os.getenv("API_FOOTBALL_KEY", "").strip()
TG_TOKEN = os.getenv("TG_TOKEN", "").strip()
TG_CHAT = os.getenv("TG_CHAT", "").strip()
CACHE_DIR = Path(os.getenv("MATRIX_CACHE_DIR", ".matrix_cache"))
CACHE_DIR.mkdir(parents=True, exist_ok=True)

BASE_URL = "https://v3.football.api-sports.io"
HEADERS = {"x-apisports-key": API_KEY}

# معرفات الدوريات (الدرجة الأولى والثانية) في API-Football
TARGET_LEAGUES = {
    140: "ES1 - La Liga",
    141: "ES2 - La Liga 2",
    78: "DE1 - Bundesliga",
    79: "DE2 - 2. Bundesliga",
    94: "PT1 - Liga Portugal",
    95: "PT2 - Liga Portugal 2",
    135: "IT1 - Serie A",
    136: "IT2 - Serie B",
    61: "FR1 - Ligue 1",
    62: "FR2 - Ligue 2",
    88: "NL1 - Eredivisie",
    89: "NL2 - Eerste Divisie",
    203: "TR1 - Super Lig",
    204: "TR2 - 1. Lig",
    144: "BE1 - Pro League",
    145: "BE2 - Challenger Pro League",
    197: "GR1 - Super League",
    198: "GR2 - Super League 2",
    283: "RO1 - Liga I",
    284: "RO2 - Liga II",
    179: "SC1 - Premiership",
    180: "SC2 - Championship",
    188: "AU1 - A-League Men",
}


def load_cache(name: str):
    path = CACHE_DIR / f"{name}.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def save_cache(name: str, data):
    path = CACHE_DIR / f"{name}.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def api_get(endpoint: str, params: dict, cache_key: str | None = None):
    if cache_key:
        cached = load_cache(cache_key)
        if cached is not None:
            return cached

    url = f"{BASE_URL}/{endpoint}"
    resp = requests.get(url, headers=HEADERS, params=params, timeout=25)
    resp.raise_for_status()
    payload = resp.json()
    data = payload.get("response", [])
    if cache_key and data:
        save_cache(cache_key, data)
    return data


def send_telegram(text: str):
    if not TG_TOKEN or not TG_CHAT:
        print("ERROR: TG_TOKEN or TG_CHAT is missing!", file=sys.stderr)
        sys.exit(1)

    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    chunks = [text[i : i + 3900] for i in range(0, len(text), 3900)] or [text]
    for idx, chunk in enumerate(chunks, 1):
        r = requests.post(
            url,
            json={
                "chat_id": TG_CHAT,
                "text": chunk,
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        print(f"Telegram chunk {idx}/{len(chunks)} status: {r.status_code}")
        if r.status_code != 200:
            print(f"Telegram error response: {r.text}", file=sys.stderr)
            sys.exit(1)


def get_season_for_date(dt: datetime) -> int:
    # موسم 2026-2027 يُرمز له بـ 2026 في API-Football
    return dt.year if dt.month >= 7 else dt.year - 1


def fetch_today_fixtures(date_str: str):
    return api_get("fixtures", {"date": date_str}, cache_key=f"fixtures_{date_str}")


def fetch_top_fouled_player_for_team(team_id: int, league_id: int, season: int):
    cache_key = f"players_t{team_id}_l{league_id}_s{season}"
    players = api_get(
        "players",
        {"team": team_id, "league": league_id, "season": season, "page": 1},
        cache_key=cache_key,
    )
    best = None
    for item in players:
        p = item.get("player", {})
        stats_list = item.get("statistics", [])
        if not stats_list:
            continue
        st = stats_list[0]
        games = st.get("games", {}) or {}
        minutes = games.get("minutes") or 0
        lineups = games.get("lineups") or 0
        fouls = st.get("fouls", {}) or {}
        fouls_drawn = fouls.get("drawn") or 0

        # شرط المشاركة شبه الأساسية ودقائق لعب جيدة
        if minutes < 450 or fouls_drawn <= 0:
            continue

        fp90 = (fouls_drawn / minutes) * 90.0
        candidate = {
            "name": p.get("name", "Unknown"),
            "minutes": minutes,
            "lineups": lineups,
            "fouls_drawn": fouls_drawn,
            "fp90": round(fp90, 2),
        }
        if best is None or (candidate["fp90"], candidate["fouls_drawn"], candidate["minutes"]) > (
            best["fp90"],
            best["fouls_drawn"],
            best["minutes"],
        ):
            best = candidate
    return best


def main():
    if not API_KEY:
        send_telegram("⚠️ DAMOUN MATRIX: مفتاح API_FOOTBALL_KEY مفقود في Secrets.")
        sys.exit(1)

    now_utc = datetime.now(timezone.utc)
    date_str = now_utc.strftime("%Y-%m-%d")
    season = get_season_for_date(now_utc)
    print(f"Scanning date={date_str}, season={season}")

    fixtures = fetch_today_fixtures(date_str)
    print(f"Total global fixtures fetched: {len(fixtures)}")

    target_fixtures = [
        fx for fx in fixtures if fx.get("league", {}).get("id") in TARGET_LEAGUES
    ]
    print(f"Target league fixtures today: {len(target_fixtures)}")

    if not target_fixtures:
        send_telegram(
            f"📊 DAMOUN MATRIX ({date_str})\n"
            f"تم فحص {len(fixtures)} مباراة اليوم، ولم توجد مباريات ضمن الدوريات الـ 12 المحددة."
        )
        return

    # لحماية حصة API-Football (100 طلب/يوم)، نحد الفحص لأول 12 مباراة مستهدفة
    max_matches_to_scan = int(os.getenv("MAX_MATCHES_SCAN", "12"))
    team_results = []
    seen_teams = set()

    for fx in target_fixtures[:max_matches_to_scan]:
        league_id = fx["league"]["id"]
        league_label = TARGET_LEAGUES.get(league_id, fx["league"]["name"])
        kickoff = fx["fixture"]["date"][11:16] + " UTC"
        home = fx["teams"]["home"]
        away = fx["teams"]["away"]
        match_label = f"{home['name']} vs {away['name']}"

        for team in (home, away):
            tid = team["id"]
            if tid in seen_teams:
                continue
            seen_teams.add(tid)
            try:
                best = fetch_top_fouled_player_for_team(tid, league_id, season)
                if best:
                    team_results.append(
                        {
                            "player": best["name"],
                            "team": team["name"],
                            "league": league_label,
                            "minutes": best["minutes"],
                            "lineups": best["lineups"],
                            "fouls_drawn": best["fouls_drawn"],
                            "fp90": best["fp90"],
                            "match": match_label,
                            "kickoff": kickoff,
                        }
                    )
            except Exception as e:
                print(f"Error fetching team {tid}: {e}", file=sys.stderr)

    # ترتيب تنازلي وأخذ أفضل 10 (لاعب واحد فقط من كل فريق)
    team_results.sort(key=lambda x: (x["fp90"], x["fouls_drawn"], x["minutes"]), reverse=True)
    top_10 = team_results[:10]

    if not top_10:
        send_telegram(
            f"📊 DAMOUN MATRIX ({date_str})\n"
            f"وُجدت {len(target_fixtures)} مباراة في الدوريات المطلوبة، "
            f"لكن لم ترجع API-Football إحصاءات أخطاء (fouls.drawn) كافية للاعبين."
        )
        return

    lines = [
        f"🔥 DAMOUN MATRIX — أكثر اللاعبين تعرضاً للأخطاء ({date_str})",
        "الشرط: لاعب واحد لكل فريق | دقائق لعب عالية | موسم 26-27",
        "",
    ]
    for i, item in enumerate(top_10, 1):
        lines.append(
            f"{i}. {item['player']} ({item['team']})\n"
            f"   🏆 {item['league']}\n"
            f"   ⚽ {item['match']} | 🕒 {item['kickoff']}\n"
            f"   🎯 أخطاء متحصل عليها: {item['fouls_drawn']} | المعدل: {item['fp90']}/90د | دقائق: {item['minutes']} ({item['lineups']} أساسي)"
        )

    message = "\n".join(lines)
    print(message)
    send_telegram(message)


if __name__ == "__main__":
    main()
