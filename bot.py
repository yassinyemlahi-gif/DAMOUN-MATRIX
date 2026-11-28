
# -*- coding: utf-8 -*-
"""
DAMOUN MATRIX RADAR
- Scans all not-started fixtures scheduled on the UTC day of activation.
- Maximum 50 prediction requests per run.
- No kickoff time window.
- No historical odds / OddsPortal condition.
- No official lineup requirement.
- Strict no-fabrication policy.
"""

import os
import sys
import time
import html
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests


# ============================================================
# CONFIGURATION
# ============================================================

API_BASE = "https://v3.football.api-sports.io"

API_KEY = os.getenv("API_FOOTBALL_KEY", "").strip()
TG_TOKEN = os.getenv("TG_TOKEN", "").strip()
TG_CHAT = os.getenv("TG_CHAT", "").strip()

MAX_ANALYSES = 50
MAX_PREDICTION_CALLS = 50
MIN_DATA_COMPLETENESS = 95

REQUEST_TIMEOUT = 25
REQUEST_DELAY = 6.5

# UTC calendar day at the moment the workflow starts.
UTC_TODAY = datetime.now(timezone.utc).date().isoformat()

# Only these competitions are prioritized.
# Lower-priority or minor regional competitions are excluded.
LEAGUE_PRIORITY = {
    "UEFA Champions League": 1,
    "UEFA Europa League": 2,
    "UEFA Conference League": 3,
    "Premier League": 4,
    "La Liga": 5,
    "Serie A": 6,
    "Bundesliga": 7,
    "Ligue 1": 8,
    "Eredivisie": 9,
    "Primeira Liga": 10,
    "Championship": 11,
    "Belgian Pro League": 12,
    "Scottish Premiership": 13,
    "Super Lig": 14,
    "Süper Lig": 14,
    "Saudi Pro League": 15,
    "Major League Soccer": 16,
    "MLS": 16,
    "Brasileirao": 17,
    "Serie A": 6,
}

# Additional league-name fragments accepted.
LEAGUE_FRAGMENTS = (
    "Premier League",
    "La Liga",
    "Serie A",
    "Bundesliga",
    "Ligue 1",
    "Eredivisie",
    "Primeira Liga",
    "Champions League",
    "Europa League",
    "Conference League",
    "Championship",
    "Belgian Pro League",
    "Scottish Premiership",
    "Super Lig",
    "Süper Lig",
    "Saudi Pro League",
    "Major League Soccer",
    "Brasileirao",
)

HEADERS = {
    "x-apisports-key": API_KEY,
    "Accept": "application/json",
    "User-Agent": "DAMOUN-MATRIX/Final",
}

session = requests.Session()
session.headers.update(HEADERS)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(text: str) -> bool:
    if not TG_TOKEN or not TG_CHAT:
        logging.error("Telegram credentials are missing.")
        return False

    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"

    # Telegram message limit is 4096 characters.
    chunks = []
    while text:
        if len(text) <= 3900:
            chunks.append(text)
            break

        split_at = text.rfind("\n", 0, 3900)
        if split_at < 1000:
            split_at = 3900

        chunks.append(text[:split_at])
        text = text[split_at:].lstrip()

    success = True

    for chunk in chunks:
        try:
            response = requests.post(
                url,
                json={
                    "chat_id": TG_CHAT,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=REQUEST_TIMEOUT,
            )

            if response.status_code != 200:
                logging.error(
                    "Telegram error %s: %s",
                    response.status_code,
                    response.text[:500],
                )
                success = False

        except requests.RequestException as exc:
            logging.error("Telegram connection error: %s", exc)
            success = False

    return success


# ============================================================
# API REQUESTS
# ============================================================

def api_get(endpoint: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    url = f"{API_BASE}/{endpoint}"

    try:
        response = session.get(
            url,
            params=params,
            timeout=REQUEST_TIMEOUT,
        )

        if response.status_code == 429:
            logging.error("API rate limit reached.")
            return None

        response.raise_for_status()
        data = response.json()

        errors = data.get("errors")
        if errors:
            logging.error("API error: %s", errors)
            return None

        return data

    except requests.RequestException as exc:
        logging.error("API request failed: %s", exc)
        return None

    except ValueError:
        logging.error("API returned invalid JSON.")
        return None


def get_today_fixtures() -> Optional[List[Dict[str, Any]]]:
    logging.info("Fetching fixtures for UTC date %s", UTC_TODAY)

    data = api_get(
        "fixtures",
        {
            "date": UTC_TODAY,
            "timezone": "UTC",
        },
    )

    if data is None:
        return None

    return data.get("response", [])


def get_prediction(fixture_id: int) -> Optional[Dict[str, Any]]:
    data = api_get(
        "predictions",
        {"fixture": fixture_id},
    )

    if data is None:
        return None

    response = data.get("response", [])

    if not response:
        return None

    return response[0]


# ============================================================
# SAFE DATA ACCESS
# ============================================================

def get_path(data: Any, path: Tuple[str, ...]) -> Any:
    current = data

    for key in path:
        if not isinstance(current, dict):
            return None

        current = current.get(key)

    return current


def valid_value(value: Any) -> bool:
    if value is None:
        return False

    if isinstance(value, str):
        return bool(value.strip())

    return True


def safe_text(value: Any, default: str = "غير متوفر") -> str:
    if not valid_value(value):
        return default

    return html.escape(str(value))


def safe_probability(value: Any) -> Optional[float]:
    if value is None:
        return None

    try:
        number = float(str(value).replace("%", "").strip())
    except (ValueError, TypeError):
        return None

    if number < 0 or number > 100:
        return None

    return number


def probability_text(value: Any) -> str:
    number = safe_probability(value)

    if number is None:
        return "غير متوفر"

    return f"{number:.1f}%"


def format_kickoff(fixture: Dict[str, Any]) -> str:
    date_value = get_path(fixture, ("fixture", "date"))

    if not date_value:
        return "غير متوفر"

    try:
        dt = datetime.fromisoformat(date_value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).strftime("%H:%M GMT")
    except (ValueError, AttributeError):
        return "غير متوفر"


# ============================================================
# FIXTURE FILTERING
# ============================================================

def is_not_started(fixture: Dict[str, Any]) -> bool:
    status = get_path(fixture, ("fixture", "status", "short"))
    return status == "NS"


def is_today_utc(fixture: Dict[str, Any]) -> bool:
    date_value = get_path(fixture, ("fixture", "date"))

    if not date_value:
        return False

    try:
        dt = datetime.fromisoformat(date_value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).date().isoformat() == UTC_TODAY
    except (ValueError, AttributeError):
        return False


def league_priority(fixture: Dict[str, Any]) -> Optional[int]:
    league_name = get_path(fixture, ("league", "name"))

    if not league_name:
        return None

    if league_name in LEAGUE_PRIORITY:
        return LEAGUE_PRIORITY[league_name]

    for index, fragment in enumerate(LEAGUE_FRAGMENTS, start=20):
        if fragment.lower() in league_name.lower():
            return index

    return None


def prepare_candidates(
    fixtures: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:

    candidates = []

    for fixture in fixtures:
        if not is_not_started(fixture):
            continue

        if not is_today_utc(fixture):
            continue

        priority = league_priority(fixture)

        if priority is None:
            continue

        fixture_id = get_path(fixture, ("fixture", "id"))

        if not fixture_id:
            continue

        fixture["_matrix_priority"] = priority
        candidates.append(fixture)

    candidates.sort(
        key=lambda item: (
            item.get("_matrix_priority", 999),
            get_path(item, ("fixture", "date")) or "",
        )
    )

    return candidates


# ============================================================
# DATA COMPLETENESS
# ============================================================

REQUIRED_FIELDS = [
    ("percent", "home"),
    ("percent", "draw"),
    ("percent", "away"),
    ("under_over",),
    ("goals", "home"),
    ("goals", "away"),
    ("comparison", "form", "home"),
    ("comparison", "form", "away"),
]


def calculate_completeness(
    prediction: Dict[str, Any]
) -> Tuple[float, List[str]]:

    available = 0
    missing = []

    for path in REQUIRED_FIELDS:
        value = get_path(prediction, path)

        if valid_value(value):
            available += 1
        else:
            missing.append(".".join(path))

    percentage = (available / len(REQUIRED_FIELDS)) * 100

    return percentage, missing


# ============================================================
# ANALYSIS
# ============================================================

def get_match_names(fixture: Dict[str, Any]) -> Tuple[str, str]:
    home = safe_text(get_path(fixture, ("teams", "home", "name")))
    away = safe_text(get_path(fixture, ("teams", "away", "name")))
    return home, away


def get_winner_text(
    prediction: Dict[str, Any],
    fixture: Dict[str, Any]
) -> str:

    winner = prediction.get("winner")

    if not isinstance(winner, dict):
        return "غير متوفر"

    winner_id = winner.get("id")
    home_id = get_path(fixture, ("teams", "home", "id"))
    away_id = get_path(fixture, ("teams", "away", "id"))

    if winner_id == home_id:
        return "فوز صاحب الأرض (1)"

    if winner_id == away_id:
        return "فوز الضيف (2)"

    if winner.get("name"):
        return safe_text(winner.get("name"))

    return "غير متوفر"


def get_double_chance(
    prediction: Dict[str, Any],
    fixture: Dict[str, Any]
) -> str:

    win_or_draw = prediction.get("win_or_draw")

    if not isinstance(win_or_draw, dict):
        return "غير متوفر"

    team_id = get_path(win_or_draw, ("team", "id"))

    home_id = get_path(fixture, ("teams", "home", "id"))
    away_id = get_path(fixture, ("teams", "away", "id"))

    if team_id == home_id:
        return "1X — فوز صاحب الأرض أو التعادل"

    if team_id == away_id:
        return "X2 — فوز الضيف أو التعادل"

    return "غير متوفر"


def get_goal_prediction(
    prediction: Dict[str, Any],
    side: str
) -> str:

    value = get_path(prediction, ("goals", side))

    if not valid_value(value):
        return "غير متوفر"

    return safe_text(value)


def get_form(
    prediction: Dict[str, Any],
    side: str
) -> str:

    value = get_path(prediction, ("comparison", "form", side))

    if not valid_value(value):
        return "غير متوفر"

    return safe_text(value)


def analyse_prediction(
    fixture: Dict[str, Any],
    prediction: Dict[str, Any],
    completeness: float,
) -> str:

    home, away = get_match_names(fixture)

    league = safe_text(get_path(fixture, ("league", "name")))
    country = safe_text(get_path(fixture, ("league", "country")))
    kickoff = format_kickoff(fixture)

    percent = prediction.get("percent", {})
    if not isinstance(percent, dict):
        percent = {}

    winner = get_winner_text(prediction, fixture)
    double_chance = get_double_chance(prediction, fixture)

    under_over = prediction.get("under_over")
    if not valid_value(under_over):
        under_over_text = "غير متوفر"
    else:
        under_over_text = safe_text(under_over)

    home_goals = get_goal_prediction(prediction, "home")
    away_goals = get_goal_prediction(prediction, "away")

    advice = prediction.get("advice")
    if not valid_value(advice):
        advice_text = "غير متوفر"
    else:
        advice_text = safe_text(advice)

    lines = [
        "━━━━━━━━━━━━━━━━━━━━",
        f"⚽ <b>{home} × {away}</b>",
        f"🏆 {league} | {country}",
        f"🕒 {kickoff}",
        "━━━━━━━━━━━━━━━━━━━━",
        "📊 <b>1. احتمالات الفائز</b>",
        f"1️⃣ فوز صاحب الأرض: {probability_text(percent.get('home'))}",
        f"❌ التعادل: {probability_text(percent.get('draw'))}",
        f"2️⃣ فوز الضيف: {probability_text(percent.get('away'))}",
        "",
        "🔐 <b>2. الفرصة المزدوجة</b>",
        double_chance,
        "",
        "⚽ <b>3. مجموع أهداف المباراة</b>",
        under_over_text,
        "",
        "🥅 <b>4. أهداف الفريقين</b>",
        f"صاحب الأرض: {home_goals}",
        f"الفريق الضيف: {away_goals}",
        "",
        "📈 <b>5. مقارنة الفورمة</b>",
        f"صاحب الأرض: {get_form(prediction, 'home')}",
        f"الفريق الضيف: {get_form(prediction, 'away')}",
        "",
        "🧠 <b>نصيحة API-Football</b>",
        advice_text,
        "",
        f"📋 اكتمال الحقول المطلوبة: {completeness:.0f}%",
        "ℹ️ هذه توقعات إحصائية وليست ضماناً للنتيجة.",
    ]

    return "\n".join(lines)


# ============================================================
# MAIN RADAR
# ============================================================

def main():

    if not API_KEY:
        logging.error("API_FOOTBALL_KEY is missing.")
        telegram_send("⛔ DAMOUN MATRIX: مفتاح API_FOOTBALL_KEY غير موجود.")
        sys.exit(1)

    if not TG_TOKEN or not TG_CHAT:
        logging.error("Telegram credentials are missing.")
        sys.exit(1)

    start_time = datetime.now(timezone.utc)

    telegram_send(
        "🛰️ <b>DAMOUN MATRIX RADAR</b>\n"
        f"📅 التاريخ: {UTC_TODAY} UTC\n"
        "🔄 بدأ فحص مباريات اليوم التي لم تنطلق بعد.\n"
        "🎯 الحد الأقصى للتحليل التفصيلي: 50 مباراة\n"
        "🛡️ سياسة منع اختلاق البيانات مفعّلة."
    )

    fixtures = get_today_fixtures()

    if fixtures is None:
        telegram_send(
            "⛔ تعذر جلب مباريات اليوم من API-Football.\n"
            "لم يتم إصدار أي توقعات."
        )
        sys.exit(1)

    candidates = prepare_candidates(fixtures)

    logging.info("Fixtures returned by API: %s", len(fixtures))
    logging.info("Eligible candidates: %s", len(candidates))

    if not candidates:
        telegram_send(
            "📭 <b>DAMOUN MATRIX</b>\n"
            f"لا توجد مباريات مؤهلة لم يتم انطلاقها بتاريخ {UTC_TODAY} UTC "
            "ضمن قائمة البطولات المعتمدة."
        )
        return

    analysed = 0
    rejected = 0
    api_calls = 1  # Fixtures request
    prediction_attempts = 0
    api_errors = 0

    results = []

    for fixture in candidates:

        if analysed >= MAX_ANALYSES:
            break

        if prediction_attempts >= MAX_PREDICTION_CALLS:
            break

        fixture_id = get_path(fixture, ("fixture", "id"))

        prediction_attempts += 1
        api_calls += 1

        prediction = get_prediction(fixture_id)

        if prediction is None:
            rejected += 1
            api_errors += 1
            logging.warning(
                "No prediction data for fixture %s",
                fixture_id
            )
            time.sleep(REQUEST_DELAY)
            continue

        completeness, missing = calculate_completeness(prediction)

        if completeness < MIN_DATA_COMPLETENESS:
            rejected += 1
            logging.info(
                "Rejected fixture %s: %.1f%% completeness. Missing: %s",
                fixture_id,
                completeness,
                ", ".join(missing)
            )
            time.sleep(REQUEST_DELAY)
            continue

        results.append(
            analyse_prediction(
                fixture,
                prediction,
                completeness,
            )
        )

        analysed += 1

        logging.info(
            "Accepted fixture %s | completeness %.1f%%",
            fixture_id,
            completeness
        )

        time.sleep(REQUEST_DELAY)

    elapsed = (
        datetime.now(timezone.utc) - start_time
    ).total_seconds()

    summary = [
        "🛰️ <b>DAMOUN MATRIX — التقرير النهائي</b>",
        f"📅 التاريخ المعتمد: {UTC_TODAY} UTC",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📡 المباريات التي جلبها API: {len(fixtures)}",
        f"🔎 المباريات المرشحة بعد الفلترة: {len(candidates)}",
        f"🎯 الحد الأقصى للتحليل: {MAX_ANALYSES}",
        f"📊 محاولات جلب التوقعات: {prediction_attempts}",
        f"✅ المباريات المقبولة للتحليل: {analysed}",
        f"⛔ المباريات المستبعدة: {rejected}",
        f"⚠️ أخطاء أو بيانات توقع غير متاحة: {api_errors}",
        f"🔢 طلبات API المستعملة في هذه العملية: {api_calls}",
        f"⏱️ مدة التنفيذ: {elapsed / 60:.1f} دقيقة",
        "━━━━━━━━━━━━━━━━━━━━",
        "📌 لا يوجد شرط OddsPortal أو تحقق تاريخي من حركة السوق.",
        "📌 لا يوجد شرط للتشكيلات الرسمية.",
        "📌 لا يتم اعتبار البيانات الناقصة صفراً.",
        "📌 لم يتم اختلاق توافق مع BetMines أو FootyStats أو Forebet.",
    ]

    if analysed == 0:
        summary.append("")
        summary.append(
            "⚠️ لم يتم العثور على مباريات تستوفي شرط اكتمال البيانات."
        )

    telegram_send("\n".join(summary))

    for result in results:
        telegram_send(result)
        time.sleep(1)

    logging.info("DAMOUN MATRIX finished.")


if __name__ == "__main__":
    main()
