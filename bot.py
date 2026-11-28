# -*- coding: utf-8 -*-
# DAMOUN MATRIX — Manual Radar Scanner
# API-Football Free plan
# Zero Fabrication Policy

import os
import html
import time
import datetime as dt
import requests

TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT = os.environ["TG_CHAT"]
API_KEY = os.environ["API_FOOTBALL_KEY"]

API = "https://v3.football.api-sports.io"
TELEGRAM_API = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"

HDRS = {"x-apisports-key": API_KEY}
UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC)

# Match window
WIN_LO = 40
WIN_HI = 100

# Double Chance threshold
DOUBLE_CHANCE_MIN = 55

# API-Football Free protection
API_DELAY_SECONDS = 6.5
MAX_API_CALLS_PER_RUN = 9
MAX_PREDICTIONS = 6
MAX_429_RETRIES = 1

# Strict market rule:
# No verified historical market data = final PASS
MARKET_WINDOW_HOURS = 12
MARKET_SOURCE = "OddsPortal"

_session = requests.Session()
_last_api_call = 0.0
_api_calls = 0
_api_errors = 0
_api_quota_daily = None
_api_quota_minute = None


def tg(message):
    chunks = [
        message[i:i + 3800]
        for i in range(0, len(message), 3800)
    ] or ["(empty)"]

    for chunk in chunks:
        response = requests.post(
            TELEGRAM_API,
            json={
                "chat_id": TG_CHAT,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=30,
        )
        response.raise_for_status()


def wait_for_api_slot():
    global _last_api_call

    if _last_api_call:
        elapsed = time.monotonic() - _last_api_call
        remaining = API_DELAY_SECONDS - elapsed

        if remaining > 0:
            time.sleep(remaining)

    _last_api_call = time.monotonic()


def read_quota_headers(response):
    global _api_quota_daily, _api_quota_minute

    headers = response.headers

    _api_quota_daily = headers.get(
        "x-ratelimit-requests-remaining",
        _api_quota_daily
    )

    _api_quota_minute = headers.get(
        "x-ratelimit-requests-minute-remaining",
        _api_quota_minute
    )


def api(path, **params):
    global _api_calls, _api_errors

    for attempt in range(MAX_429_RETRIES + 1):

        if _api_calls >= MAX_API_CALLS_PER_RUN:
            print("API budget reached; skipping", path)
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
                        wait_seconds = max(60, int(retry_after))
                    except (TypeError, ValueError):
                        wait_seconds = 65

                    print(f"API 429; waiting {wait_seconds}s")
                    time.sleep(wait_seconds)
                    continue

                print("API 429 persisted:", path)
                return None

            response.raise_for_status()
            payload = response.json()

            if payload.get("errors"):
                _api_errors += 1
                print("API returned errors:", payload["errors"])
                return None

            return payload.get("response", []) or []

        except (requests.RequestException, ValueError) as error:
            _api_errors += 1
            print("API error:", path, error)
            return None

    return None


def pct(value):
    if value is None:
        return None

    try:
        number = float(str(value).replace("%", "").strip())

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
        return (
            prediction.get("teams", {})
            .get(side, {})
            .get("last_5", {})
            .get("form", "")
            or ""
        ).upper()
    except (AttributeError, TypeError):
        return ""


def form_count(form, allowed):
    if not form:
        return None

    return sum(1 for char in form if char in allowed)


def calculate_double_chance(p_home, p_draw, p_away):
    """
    Calculate only from actual API-Football percentages.
    No missing values are estimated.
    """

    if any(x is None for x in (p_home, p_draw, p_away)):
        return []

    return [
        ("1X", round(p_home + p_draw, 1)),
        ("X2", round(p_draw + p_away, 1)),
        ("12", round(p_home + p_away, 1)),
    ]


def evaluate_form(selection, home_form, away_form):
    """
    Form is a supporting indicator, not a replacement
    for missing probabilities or market information.
    """

    if selection == "1X":
        count = form_count(home_form, "WD")
        return count is not None and count >= 3

    if selection == "X2":
        count = form_count(away_form, "WD")
        return count is not None and count >= 3

    if selection == "12":
        home_count = form_count(home_form, "W")
        away_count = form_count(away_form, "W")

        return (
            home_count is not None
            and away_count is not None
            and (home_count >= 3 or away_count >= 3)
        )

    return False


def analyse_fixture(fixture, minutes):
    fixture_id = fixture["fixture"]["id"]

    home = fixture["teams"]["home"]["name"]
    away = fixture["teams"]["away"]["name"]
    league = fixture["league"]["name"]
    ko = kickoff(fixture).strftime("%H:%M")

    result = {
        "fixture": fixture,
        "minutes": minutes,
        "home": home,
        "away": away,
        "league": league,
        "ko": ko,
        "prediction_available": False,
        "p_home": None,
        "p_draw": None,
        "p_away": None,
        "home_form": "",
        "away_form": "",
        "selection": None,
        "dc_probability": None,
        "form_ok": False,
        "model_ok": False,
        "market_state": "MARKET DATA INSUFFICIENT",
        "news_state": "NO VERIFIED NEWS DATA",
        "verdict": "PASS",
    }

    prediction_result = api(
        "/predictions",
        fixture=fixture_id
    )

    if not prediction_result:
        return result

    prediction = prediction_result[0]

    percentages = (
        prediction.get("predictions", {})
        .get("percent", {})
    )

    p_home = pct(percentages.get("home"))
    p_draw = pct(percentages.get("draw"))
    p_away = pct(percentages.get("away"))

    result["p_home"] = p_home
    result["p_draw"] = p_draw
    result["p_away"] = p_away
    result["prediction_available"] = True

    result["home_form"] = safe_form(prediction, "home")
    result["away_form"] = safe_form(prediction, "away")

    dc_options = calculate_double_chance(
        p_home,
        p_draw,
        p_away
    )

    if not dc_options:
        return result

    # Highest calculated Double Chance probability
    selection, probability = max(
        dc_options,
        key=lambda item: item[1]
    )

    result["selection"] = selection
    result["dc_probability"] = probability

    result["model_ok"] = (
        probability >= DOUBLE_CHANCE_MIN
    )

    result["form_ok"] = evaluate_form(
        selection,
        result["home_form"],
        result["away_form"]
    )

    # OddsPortal free access is not treated as an API.
    # No automatic historical odds are claimed.
    # Market verification remains unavailable.

    # Strict final gate:
    # Missing verified 12h market history = PASS.
    result["verdict"] = "PASS"

    return result


def format_match(item):
    esc = html.escape

    lines = [
        f"\n⚽ <b>{esc(item['home'])} × "
        f"{esc(item['away'])}</b>",
        f"🏆 {esc(item['league'])}",
        f"🕒 {item['ko']} GMT "
        f"(بعد {item['minutes']} دقيقة)",
    ]

    if item["prediction_available"]:
        values = (
            f"1={item['p_home'] if item['p_home'] is not None else 'N/A'}% | "
            f"X={item['p_draw'] if item['p_draw'] is not None else 'N/A'}% | "
            f"2={item['p_away'] if item['p_away'] is not None else 'N/A'}%"
        )

        lines.append(f"📊 النموذج: {values}")

        if item["selection"] is not None:
            lines.append(
                f"🎯 Double Chance: <b>{item['selection']}</b> "
                f"({item['dc_probability']}%)"
            )

            lines.append(
                "عتبة النموذج: "
                f"{DOUBLE_CHANCE_MIN}% "
                f"{'✅' if item['model_ok'] else '❌'}"
            )

        lines.append(
            f"الفورمة: {esc(item['home_form'] or 'غير متوفرة')} | "
            f"{esc(item['away_form'] or 'غير متوفرة')} "
            f"{'✅' if item['form_ok'] else '⚠️'}"
        )

    else:
        lines.append(
            "📊 النموذج: غير متوفر — لا اختلاق للأرقام"
        )

    lines.append(
        "📉 السوق آخر 12 ساعة: "
        "<b>غير متوفر / لم يتم التحقق</b>"
    )

    lines.append(
        "📰 أخبار الغيابات: "
        "لا توجد بيانات موثوقة متاحة في هذا الفحص"
    )

    lines.append(
        "🔎 التشكيلات الرسمية: لا تُستخدم في شروط MATRIX"
    )

    lines.append(
        "<b>⛔ القرار النهائي: PASS</b>"
    )

    return "\n".join(lines)


def main():
    global _api_calls, _api_errors

    day = NOW.strftime("%Y-%m-%d")
    dates_to_scan = [day]

    if NOW.hour >= 22:
        tomorrow = (
            NOW + dt.timedelta(days=1)
        ).strftime("%Y-%m-%d")
        dates_to_scan.append(tomorrow)

    fixtures = []
    fixtures_failed = False

    for scan_day in dates_to_scan:
        response = api(
            "/fixtures",
            date=scan_day,
            timezone="UTC"
        )

        if response is None:
            fixtures_failed = True
        else:
            fixtures.extend(response)

    soon = []

    for fixture in fixtures:
        try:
            minutes = (
                kickoff(fixture) - NOW
            ).total_seconds() / 60

            status = fixture["fixture"]["status"]["short"]

            if (
                WIN_LO <= minutes <= WIN_HI
                and status in ("NS", "TBD")
            ):
                soon.append((fixture, int(minutes)))

        except (KeyError, TypeError, ValueError):
            continue

    soon.sort(key=lambda item: item[1])

    # Reserve API calls for fixture retrieval.
    prediction_budget = max(
        0,
        MAX_API_CALLS_PER_RUN - len(dates_to_scan)
    )

    prediction_limit = min(
        MAX_PREDICTIONS,
        prediction_budget
    )

    selected = soon[:prediction_limit]

    lines = [
        f"🛰️ <b>DAMOUN MATRIX Radar</b> — "
        f"{NOW.strftime('%H:%M')} GMT | {day}",
        "",
        f"تم فحص {len(fixtures)} مباراة.",
        f"المباريات ضمن نافذة {WIN_LO}–{WIN_HI} دقيقة: "
        f"{len(soon)}.",
        f"حد التحليل: {len(selected)} مباريات.",
        "",
        "⚙️ الاستراتيجية: Double Chance",
        f"الحد الأدنى للنموذج: {DOUBLE_CHANCE_MIN}%",
        f"نافذة السوق المطلوبة: آخر {MARKET_WINDOW_HOURS} ساعة",
        f"مصدر السوق المستهدف: {MARKET_SOURCE} المجاني",
        "",
        "⚠️ لا يوجد اتصال آلي موثوق ومصرح به بسجل OddsPortal.",
        "لذلك لا يمكن تأكيد استقرار السوق في هذا التشغيل.",
        "سيبقى القرار النهائي PASS عند غياب بيانات السوق.",
    ]

    analysed = []

    for fixture, minutes in selected:
        item = analyse_fixture(fixture, minutes)
        analysed.append(item)
        lines.append(format_match(item))

    if not soon:
        lines.append(
            "\nلا توجد مباريات تبدأ ضمن النافذة المحددة."
        )

    elif not selected:
        lines.append(
            "\nلم يتم تحليل مباريات إضافية بسبب حد API."
        )

    if fixtures_failed:
        lines.append(
            "\n⚠️ تعذر جلب بيانات يوم واحد على الأقل؛ "
            "قد تكون قائمة المباريات غير مكتملة."
        )

    model_candidates = sum(
        1 for item in analysed
        if item["model_ok"] and item["form_ok"]
    )

    final_candidates = sum(
        1 for item in analysed
        if item["verdict"] != "PASS"
    )

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━",
        f"📋 المباريات المحللة: {len(analysed)}",
        f"مرشحو النموذج والفورمة: {model_candidates}",
        f"الترشيحات النهائية: {final_candidates}",
        "",
        "📉 السوق: غير متحقق — لا بيانات تاريخية موثوقة",
        "📰 الأخبار: لا تُفترض الغيابات دون مصدر موثوق",
        "🧠 التشكيلات: محذوفة من شروط التحليل",
        "",
        "🛡️ ZERO FABRICATION POLICY",
        "لا أرقام مختلقة — لا ثقة مصطنعة — PASS عند نقص البيانات.",
        "",
        f"API: {_api_calls} طلبات | أخطاء: {_api_errors}",
        f"المتبقي اليومي: {_api_quota_daily or 'غير متاح'}",
        f"المتبقي للدقيقة: {_api_quota_minute or 'غير متاح'}",
    ])

    tg("\n".join(lines))


if __name__ == "__main__":
    main()
