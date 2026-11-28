
# -*- coding: utf-8 -*-
# DAMOUN MATRIX — Daily Multi-Market Radar
# API-Football Free Plan
# ZERO FABRICATION POLICY

import os
import html
import time
import datetime as dt
import requests


# =====================================================
# 1. CONFIGURATION
# =====================================================

TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT = os.environ["TG_CHAT"]
API_KEY = os.environ["API_FOOTBALL_KEY"]

API = "https://v3.football.api-sports.io"
TELEGRAM_API = (
    f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
)

HDRS = {"x-apisports-key": API_KEY}

UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC)

MAX_PREDICTIONS = 50
MAX_API_CALLS_PER_RUN = 51

MIN_DATA_COMPLETENESS = 95
DOUBLE_CHANCE_MIN = 55

API_DELAY_SECONDS = 6.5
MAX_429_RETRIES = 1

# League priority: 1 = highest, 2 = secondary
TOP_LEAGUES = {
    "Premier League": 1,
    "La Liga": 1,
    "Serie A": 1,
    "Bundesliga": 1,
    "Ligue 1": 1,
    "Eredivisie": 1,
    "Primeira Liga": 1,
    "Champions League": 1,
    "UEFA Champions League": 1,
    "Europa League": 1,
    "UEFA Europa League": 1,
    "Conference League": 1,
    "UEFA Conference League": 1,

    "Saudi Pro League": 2,
    "Brasileirão Série A": 2,
    "Major League Soccer": 2,
    "MLS": 2,
    "Jupiler Pro League": 2,
    "Süper Lig": 2,
    "Scottish Premiership": 2,
    "Championship": 2,
}


# =====================================================
# 2. GLOBALS
# =====================================================

_session = requests.Session()

_last_api_call = 0.0
_api_calls = 0
_api_errors = 0

_api_quota_daily = None
_api_quota_minute = None


# =====================================================
# 3. TELEGRAM
# =====================================================

def tg_send_chunk(message):

    response = requests.post(
        TELEGRAM_API,
        json={
            "chat_id": TG_CHAT,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=30,
    )

    response.raise_for_status()


def tg_send_blocks(blocks):

    current = ""

    for block in blocks:

        candidate = (
            current + "\n\n" + block
            if current else block
        )

        if len(candidate) > 3800 and current:
            tg_send_chunk(current)
            current = block
        else:
            current = candidate

    if current:
        tg_send_chunk(current)


# =====================================================
# 4. API PROTECTION
# =====================================================

def wait_for_api_slot():

    global _last_api_call

    if _last_api_call:

        elapsed = time.monotonic() - _last_api_call
        remaining = API_DELAY_SECONDS - elapsed

        if remaining > 0:
            time.sleep(remaining)

    _last_api_call = time.monotonic()


def read_quota_headers(response):

    global _api_quota_daily
    global _api_quota_minute

    headers = response.headers

    _api_quota_daily = headers.get(
        "x-ratelimit-requests-remaining",
        _api_quota_daily
    )

    _api_quota_minute = headers.get(
        "X-RateLimit-Remaining",
        _api_quota_minute
    )


def api(path, **params):

    global _api_calls
    global _api_errors

    for attempt in range(MAX_429_RETRIES + 1):

        if _api_calls >= MAX_API_CALLS_PER_RUN:
            print("API budget reached:", path)
            return None

        wait_for_api_slot()
        _api_calls += 1

        try:

            response = _session.get(
                API + path,
                headers=HDRS,
                params=params,
                timeout=30
            )

            read_quota_headers(response)

            if response.status_code == 429:

                _api_errors += 1

                if attempt < MAX_429_RETRIES:

                    retry_after = response.headers.get(
                        "Retry-After", ""
                    )

                    try:
                        wait_seconds = max(
                            60, int(retry_after)
                        )
                    except (TypeError, ValueError):
                        wait_seconds = 65

                    print(
                        f"API 429: waiting {wait_seconds}s"
                    )

                    time.sleep(wait_seconds)
                    continue

                print("API 429 persisted:", path)
                return None

            response.raise_for_status()

            payload = response.json()

            if payload.get("errors"):

                _api_errors += 1

                print(
                    "API errors:",
                    payload["errors"]
                )

                return None

            return payload.get("response", []) or []

        except (
            requests.RequestException,
            ValueError
        ) as error:

            _api_errors += 1
            print("API error:", path, error)
            return None

    return None


# =====================================================
# 5. DATA HELPERS
# =====================================================

def pct(value):

    if value is None:
        return None

    try:

        number = float(
            str(value).replace("%", "").strip()
        )

        if not 0 <= number <= 100:
            return None

        return round(number, 1)

    except (TypeError, ValueError):
        return None


def kickoff(fixture):

    value = fixture["fixture"]["date"]

    return dt.datetime.fromisoformat(
        value.replace("Z", "+00:00")
    ).astimezone(UTC)


def safe_form(prediction, side):

    try:

        value = (
            prediction.get("teams", {})
            .get(side, {})
            .get("last_5", {})
            .get("form", "")
        )

        return str(value or "").upper().replace(" ", "")

    except (AttributeError, TypeError):
        return ""


def form_count(form, allowed):

    if not form:
        return None

    return sum(
        1 for character in form
        if character in allowed
    )


def clean_text(value):

    if value is None:
        return None

    value = str(value).strip()

    if not value:
        return None

    if value.lower() in ("null", "none", "n/a"):
        return None

    return value


# =====================================================
# 6. MATCH WINNER
# =====================================================

def analyse_winner(
    prediction_data,
    home,
    away,
    p_home,
    p_draw,
    p_away
):

    winner = prediction_data.get("winner") or {}

    winner_name = clean_text(winner.get("name"))
    winner_comment = clean_text(winner.get("comment"))

    available = [
        ("1", p_home, home),
        ("X", p_draw, "Draw"),
        ("2", p_away, away),
    ]

    available = [
        item for item in available
        if item[1] is not None
    ]

    if available:

        best = max(
            available,
            key=lambda item: item[1]
        )

        probability = best[1]
        selection = best[0]

    else:
        probability = None
        selection = None

    return {
        "winner_name": winner_name,
        "winner_comment": winner_comment,
        "selection": selection,
        "probability": probability,
    }


# =====================================================
# 7. DOUBLE CHANCE
# =====================================================

def calculate_double_chance(
    p_home,
    p_draw,
    p_away
):

    if any(
        value is None
        for value in (p_home, p_draw, p_away)
    ):
        return []

    return [
        ("1X", round(p_home + p_draw, 1)),
        ("X2", round(p_draw + p_away, 1)),
        ("12", round(p_home + p_away, 1)),
    ]


# =====================================================
# 8. GOALS MARKETS
# =====================================================

def interpret_goal_line(value):

    value = clean_text(value)

    if not value:
        return None

    try:

        number = float(value)

        if number < 0:
            return f"Under {abs(number):g}"

        if number > 0:
            return f"Over {number:g}"

        return None

    except (TypeError, ValueError):
        return value


def analyse_goals(prediction_data):

    under_over = clean_text(
        prediction_data.get("under_over")
    )

    goals = prediction_data.get("goals") or {}

    home_goals = interpret_goal_line(
        goals.get("home")
    )

    away_goals = interpret_goal_line(
        goals.get("away")
    )

    return {
        "total_goals": under_over,
        "home_goals": home_goals,
        "away_goals": away_goals,
    }


# =====================================================
# 9. FORM SUPPORT
# =====================================================

def evaluate_form(
    selection,
    home_form,
    away_form
):

    if selection == "1X":

        count = form_count(home_form, "WD")

        return count is not None and count >= 3

    if selection == "X2":

        count = form_count(away_form, "WD")

        return count is not None and count >= 3

    if selection == "12":

        home_wins = form_count(home_form, "W")
        away_wins = form_count(away_form, "W")

        return (
            home_wins is not None
            and away_wins is not None
            and (
                home_wins >= 3
                or away_wins >= 3
            )
        )

    return False


# =====================================================
# 10. DATA COMPLETENESS
# =====================================================

def calculate_data_completeness(prediction):

    prediction_data = prediction.get("predictions", {}) or {}
    percentages = prediction_data.get("percent", {}) or {}
    goals = prediction_data.get("goals", {}) or {}

    home_form = safe_form(prediction, "home")
    away_form = safe_form(prediction, "away")

    checks = []

    # Three match probabilities
    checks.extend([
        pct(percentages.get("home")) is not None,
        pct(percentages.get("draw")) is not None,
        pct(percentages.get("away")) is not None,
    ])

    # Three goal fields
    checks.extend([
        clean_text(prediction_data.get("under_over")) is not None,
        clean_text(goals.get("home")) is not None,
        clean_text(goals.get("away")) is not None,
    ])

    # Ten recent form results
    checks.extend([
        len(home_form) >= 5,
        len(away_form) >= 5,
    ])

    checks.extend([
        c in "WDL" for c in home_form[:5]
    ] if len(home_form) >= 5 else [False] * 5)

    checks.extend([
        c in "WDL" for c in away_form[:5]
    ] if len(away_form) >= 5 else [False] * 5)

    total = len(checks)
    available = sum(checks)

    completeness = round(
        (available / total) * 100, 1
    ) if total else 0

    return completeness


# =====================================================
# 11. FULL MATCH ANALYSIS
# =====================================================

def analyse_fixture(fixture, minutes):

    fixture_id = fixture["fixture"]["id"]

    home = fixture["teams"]["home"]["name"]
    away = fixture["teams"]["away"]["name"]

    league = fixture["league"]["name"]

    ko = kickoff(fixture).strftime("%H:%M")

    item = {
        "fixture_id": fixture_id,
        "home": home,
        "away": away,
        "league": league,
        "ko": ko,
        "minutes": minutes,

        "prediction_available": False,

        "p_home": None,
        "p_draw": None,
        "p_away": None,

        "winner": None,
        "double_chance": [],
        "goals": {},

        "home_form": "",
        "away_form": "",

        "form_ok": False,

        "data_completeness": 0,
        "qualified": False,
    }

    prediction_result = api(
        "/predictions",
        fixture=fixture_id
    )

    if not prediction_result:
        return item

    prediction = prediction_result[0]

    prediction_data = (
        prediction.get("predictions", {}) or {}
    )

    percentages = (
        prediction_data.get("percent", {}) or {}
    )

    p_home = pct(percentages.get("home"))
    p_draw = pct(percentages.get("draw"))
    p_away = pct(percentages.get("away"))

    item["p_home"] = p_home
    item["p_draw"] = p_draw
    item["p_away"] = p_away

    item["home_form"] = safe_form(
        prediction, "home"
    )

    item["away_form"] = safe_form(
        prediction, "away"
    )

    item["prediction_available"] = True

    item["winner"] = analyse_winner(
        prediction_data,
        home,
        away,
        p_home,
        p_draw,
        p_away
    )

    item["double_chance"] = calculate_double_chance(
        p_home,
        p_draw,
        p_away
    )

    item["goals"] = analyse_goals(
        prediction_data
    )

    if item["double_chance"]:

        best_dc = max(
            item["double_chance"],
            key=lambda x: x[1]
        )

        item["form_ok"] = evaluate_form(
            best_dc[0],
            item["home_form"],
            item["away_form"]
        )

    item["data_completeness"] = (
        calculate_data_completeness(prediction)
    )

    item["qualified"] = (
        item["data_completeness"] >= MIN_DATA_COMPLETENESS
    )

    return item


# =====================================================
# 12. FORMAT MATCH REPORT
# =====================================================

def format_match(item):

    esc = html.escape

    lines = [
        f"⚽ <b>{esc(item['home'])} × {esc(item['away'])}</b>",
        f"🏆 {esc(item['league'])}",
        f"🕒 {item['ko']} GMT (بعد {item['minutes']} دقيقة)",
    ]

    if not item["prediction_available"]:

        lines.extend([
            "",
            "❌ النموذج: لا توجد بيانات توقعات.",
            "لا يتم اختلاق أي نسب أو توقعات.",
        ])

    else:

        def show_pct(value):
            return (
                f"{value}%"
                if value is not None
                else "غير متوفر"
            )

        lines.extend([
            "",
            "🏆 <b>1. نتيجة المباراة</b>",
            f"فوز صاحب الأرض: {show_pct(item['p_home'])}",
            f"التعادل: {show_pct(item['p_draw'])}",
            f"فوز الضيف: {show_pct(item['p_away'])}",
        ])

        winner = item["winner"] or {}

        if winner.get("winner_name"):
            lines.append(
                "توقع الفائز من النموذج: "
                f"<b>{esc(winner['winner_name'])}</b>"
            )

        if winner.get("winner_comment"):
            lines.append(
                "تعليق النموذج: "
                f"{esc(winner['winner_comment'])}"
            )

        if winner.get("selection"):
            lines.append(
                "أعلى احتمال منفرد: "
                f"{winner['selection']} "
                f"({winner['probability']}%)"
            )

        lines.extend([
            "",
            "🔄 <b>2. Double Chance</b>",
        ])

        if item["double_chance"]:

            for selection, probability in item["double_chance"]:

                status = (
                    "✅"
                    if probability >= DOUBLE_CHANCE_MIN
                    else "⚠️"
                )

                lines.append(
                    f"{selection}: {probability}% {status}"
                )

        else:
            lines.append(
                "بيانات Double Chance غير مكتملة."
            )

        goals = item["goals"] or {}

        lines.extend([
            "",
            "⚽ <b>3. عدد الأهداف</b>",
        ])

        if goals.get("total_goals"):
            lines.append(
                "خط إجمالي الأهداف من النموذج: "
                f"{esc(goals['total_goals'])}"
            )
        else:
            lines.append(
                "خط إجمالي الأهداف: غير متوفر"
            )

        if goals.get("home_goals"):
            lines.append(
                "أهداف صاحب الأرض: "
                f"{esc(goals['home_goals'])}"
            )

        if goals.get("away_goals"):
            lines.append(
                "أهداف الضيف: "
                f"{esc(goals['away_goals'])}"
            )

        if not any(goals.values()):
            lines.append(
                "لا توجد توقعات أهداف صالحة."
            )

        lines.extend([
            "",
            "📈 <b>4. الفورمة</b>",
            f"{esc(item['home'])}: "
            f"{esc(item['home_form'] or 'غير متوفرة')}",
            f"{esc(item['away'])}: "
            f"{esc(item['away_form'] or 'غير متوفرة')}",
            "دعم الفورمة لأفضل Double Chance: "
            f"{'✅' if item['form_ok'] else '⚠️'}",
        ])

    lines.extend([
        "",
        "📊 <b>اكتمال الإحصائيات</b>",
        f"نسبة توفر البيانات: {item['data_completeness']}%",
        (
            "✅ مستوفية لشرط MATRIX"
            if item["qualified"]
            else "❌ غير مستوفية لشرط 95%"
        ),
        "",
        "📰 أخبار الغيابات: غير متوفرة في هذا الفحص.",
        "📋 التشكيلات الرسمية: غير مستخدمة.",
    ])

    return "\n".join(lines)


# =====================================================
# 13. MAIN RADAR
# =====================================================

def main():

    global _api_calls
    global _api_errors

    day = NOW.strftime("%Y-%m-%d")

    # Fetch all fixtures for activation day
    fixtures = api(
        "/fixtures",
        date=day,
        timezone="UTC"
    )

    if fixtures is None:

        tg_send_blocks([
            "🛰️ <b>DAMOUN MATRIX RADAR</b>",
            f"📅 {day}",
            "",
            "❌ تعذر جلب مباريات اليوم من API-Football.",
            "لم يتم إجراء أي تحليل.",
            "يرجى إعادة المحاولة لاحقاً."
        ])

        return

    # Find all unstarted matches today
    unplayed = []

    for fixture in fixtures:

        try:

            match_time = kickoff(fixture)
            status = fixture["fixture"]["status"]["short"]

            if (
                match_time.date() == NOW.date()
                and match_time > NOW
                and status in ("NS", "TBD")
            ):

                minutes = int(
                    (match_time - NOW).total_seconds() / 60
                )

                league_name = fixture["league"]["name"]

                if league_name in TOP_LEAGUES:

                    priority = TOP_LEAGUES[league_name]

                    unplayed.append(
                        (fixture, minutes, priority)
                    )

        except (KeyError, TypeError, ValueError):
            continue

    # Strong leagues first, then nearest kickoff
    unplayed.sort(
        key=lambda entry: (entry[2], entry[1])
    )

    # API budget
    prediction_budget = max(
        0,
        MAX_API_CALLS_PER_RUN - _api_calls
    )

    prediction_limit = min(
        MAX_PREDICTIONS,
        prediction_budget
    )

    selected = unplayed[:prediction_limit]

    blocks = []

    header = [
        "🛰️ <b>DAMOUN MATRIX RADAR</b>",
        f"📅 {day} | {NOW.strftime('%H:%M')} GMT",
        "",
        f"📡 المباريات التي جلبها API: {len(fixtures)}",
        f"⚽ مباريات اليوم المتبقية في الدوريات المختارة: {len(unplayed)}",
        f"🔍 الحد الأقصى للتحليل: {MAX_PREDICTIONS}",
        f"📊 المباريات المختارة للتحليل: {len(selected)}",
        "",
        "🎯 <b>أسواق التحليل:</b>",
        "1. Match Winner (1 / X / 2)",
        "2. Double Chance (1X / X2 / 12)",
        "3. Total Goals",
        "4. Home Goals / Away Goals",
        "",
        f"📊 الحد الأدنى لاكتمال البيانات: {MIN_DATA_COMPLETENESS}%",
        f"🔄 عتبة Double Chance: {DOUBLE_CHANCE_MIN}%",
        "🏆 الأولوية للدوريات القوية المحددة في MATRIX.",
        "📉 التحقق التاريخي من السوق: غير مطلوب.",
        "🚫 لا اختلاق للأرقام أو الاحتمالات أو الأخبار.",
        "",
        "━━━━━━━━━━━━━━━━"
    ]

    blocks.append("\n".join(header))

    analysed = []
    qualified_count = 0
    rejected_count = 0
    unavailable_count = 0

    for fixture, minutes, priority in selected:

        try:

            item = analyse_fixture(
                fixture,
                minutes
            )

            analysed.append(item)

            if item["qualified"]:
                qualified_count += 1
            elif item["prediction_available"]:
                rejected_count += 1
            else:
                unavailable_count += 1

            blocks.append(format_match(item))

        except (KeyError, TypeError, ValueError) as error:

            print(
                "Match analysis error:",
                error
            )

            continue

    # Summary
    summary = [
        "━━━━━━━━━━━━━━━━",
        "📊 <b>ملخص DAMOUN MATRIX</b>",
        "",
        f"🔍 المباريات التي تم تحليلها: {len(analysed)}",
        f"✅ مستوفية لشرط 95%: {qualified_count}",
        f"❌ بيانات غير مكتملة: {rejected_count}",
        f"⚠️ تعذر الحصول على توقعات: {unavailable_count}",
        "",
        f"📡 طلبات API المستعملة: {_api_calls}",
        f"❗ أخطاء API: {_api_errors}",
        f"📉 الحصة اليومية المتبقية: {_api_quota_daily or 'غير متوفرة'}",
        "",
        "الاختيار يعتمد على قوة الدوري واكتمال البيانات.",
        "عدم استيفاء الشروط يعني الاستبعاد، وليس تعويض البيانات.",
    ]

    blocks.append("\n".join(summary))

    # Send all report blocks
    tg_send_blocks(blocks)


# =====================================================
# 14. START
# =====================================================

if __name__ == "__main__":
    main()
