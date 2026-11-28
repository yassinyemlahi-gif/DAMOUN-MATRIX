# -*- coding: utf-8 -*-
# DAMOUN MATRIX — Manual Radar Scanner
# Optimized for API-Football Free plan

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

NOW = dt.datetime.now(dt.timezone.utc)

WIN_LO = 40
WIN_HI = 100
MODEL_MIN = 60

# API-Football Free protection
API_DELAY_SECONDS = 6.5
MAX_API_CALLS_PER_RUN = 9
MAX_PREDICTIONS = 6
MAX_LINEUPS_CHECKS = 2
MAX_429_RETRIES = 1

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


def _wait_for_api_slot():
    global _last_api_call

    if _last_api_call:
        elapsed = time.monotonic() - _last_api_call
        remaining = API_DELAY_SECONDS - elapsed

        if remaining > 0:
            time.sleep(remaining)

    _last_api_call = time.monotonic()


def _read_quota_headers(response):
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

    if (
        _api_quota_daily is not None
        or _api_quota_minute is not None
    ):
        print(
            "API quota — daily remaining:",
            _api_quota_daily,
            "| minute remaining:",
            _api_quota_minute
        )


def api(path, **params):
    global _api_calls, _api_errors

    for attempt in range(MAX_429_RETRIES + 1):

        if _api_calls >= MAX_API_CALLS_PER_RUN:
            print("API budget reached; skipping", path)
            return None

        _wait_for_api_slot()
        _api_calls += 1

        try:
            response = _session.get(
                API + path,
                headers=HDRS,
                params=params,
                timeout=30
            )

            _read_quota_headers(response)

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

                    print(
                        f"API 429 on {path}; "
                        f"waiting {wait_seconds}s"
                    )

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
    try:
        if value is None:
            return None

        return int(
            str(value).replace("%", "").strip()
        )

    except (TypeError, ValueError):
        return None


def kickoff(fixture):
    return dt.datetime.fromisoformat(
        fixture["fixture"]["date"].replace("Z", "+00:00")
    )


def safe_form(prediction, side):
    try:
        return (
            prediction.get("teams", {})
            .get(side, {})
            .get("last_5", {})
            .get("form", "")
            or ""
        )
    except AttributeError:
        return ""


def lineup_confirmed(lineups):
    return (
        isinstance(lineups, list)
        and len(lineups) >= 2
        and all(
            len(team.get("startXI", []) or []) >= 11
            for team in lineups
        )
    )


def main():
    global _api_calls, _api_errors

    day = NOW.strftime("%Y-%m-%d")

    dates_to_scan = [day]

    if NOW.hour >= 22:
        dates_to_scan.append(
            (NOW + dt.timedelta(days=1)).strftime("%Y-%m-%d")
        )

    fixtures = []
    fixtures_failed = False

    for scan_day in dates_to_scan:
        result = api(
            "/fixtures",
            date=scan_day,
            timezone="UTC"
        )

        if result is None:
            fixtures_failed = True
        else:
            fixtures.extend(result)

    soon = []

    for fixture in fixtures:
        try:
            minutes = (
                kickoff(fixture) - NOW
            ).total_seconds() / 60.0

            status = fixture["fixture"]["status"]["short"]

            if (
                WIN_LO <= minutes <= WIN_HI
                and status in ("NS", "TBD")
            ):
                soon.append((fixture, int(minutes)))

        except (KeyError, TypeError, ValueError):
            continue

    soon.sort(key=lambda item: item[1])

    fixture_calls = len(dates_to_scan)

    prediction_limit = min(
        MAX_PREDICTIONS,
        max(
            0,
            MAX_API_CALLS_PER_RUN
            - fixture_calls
            - MAX_LINEUPS_CHECKS
        )
    )

    selected = soon[:prediction_limit]

    lines = [
        f"🛰️ <b>DAMOUN MATRIX Radar</b> — "
        f"{NOW.strftime('%H:%M')} GMT | {day}",

        f"تم فحص {len(fixtures)} مباراة؛ "
        f"{len(soon)} تبدأ خلال {WIN_LO}–{WIN_HI} دقيقة.",

        f"حد الفحص: {len(selected)} مباريات | "
        f"التشكيلات: أفضل {MAX_LINEUPS_CHECKS} مرشحين فقط."
    ]

    analysed = []

    for fixture, minutes in selected:

        fixture_id = fixture["fixture"]["id"]

        home = fixture["teams"]["home"]["name"]
        away = fixture["teams"]["away"]["name"]

        league = fixture["league"]["name"]
        ko = kickoff(fixture).strftime("%H:%M")

        prediction_result = api(
            "/predictions",
            fixture=fixture_id
        )

        prediction = (
            prediction_result[0]
            if prediction_result
            else None
        )

        p_home = p_draw = p_away = None
        advice = ""
        form_home = form_away = ""
        side = best = None

        if prediction:

            percentages = (
                prediction.get("predictions", {})
                .get("percent", {})
            )

            p_home = pct(percentages.get("home"))
            p_draw = pct(percentages.get("draw"))
            p_away = pct(percentages.get("away"))

            advice = (
                prediction.get("predictions", {})
                .get("advice", "")
                or ""
            )

            form_home = safe_form(prediction, "home")
            form_away = safe_form(prediction, "away")

            available = [
                ("1", p_home),
                ("X", p_draw),
                ("2", p_away)
            ]

            available = [
                (name, value)
                for name, value in available
                if value is not None
            ]

            if available:
                side, best = max(
                    available,
                    key=lambda item: item[1]
                )

        form_ok = (
            (side == "1" and form_home.count("W") >= 3)
            or
            (side == "2" and form_away.count("W") >= 3)
        )

        model_ok = (
            best is not None
            and best >= MODEL_MIN
        )

        analysed.append({
            "fixture": fixture,
            "minutes": minutes,
            "home": home,
            "away": away,
            "league": league,
            "ko": ko,
            "p_home": p_home,
            "p_draw": p_draw,
            "p_away": p_away,
            "side": side,
            "best": best,
            "advice": advice,
            "form_home": form_home,
            "form_away": form_away,
            "form_ok": form_ok,
            "model_ok": model_ok,
            "lineup_state": "not_checked",
            "lineups_ok": False
        })

    # Check lineups only for the strongest candidates.

    lineup_candidates = [
        item for item in analysed
        if item["model_ok"] and item["form_ok"]
    ]

    lineup_candidates.sort(
        key=lambda item: item["best"] or 0,
        reverse=True
    )

    lineup_candidates = lineup_candidates[
        :MAX_LINEUPS_CHECKS
    ]

    for item in lineup_candidates:

        fixture_id = item["fixture"]["fixture"]["id"]

        lineups = api(
            "/fixtures/lineups",
            fixture=fixture_id
        )

        if lineups is None:
            item["lineup_state"] = "api_error"

        elif lineup_confirmed(lineups):
            item["lineups_ok"] = True
            item["lineup_state"] = "confirmed"

        else:
            item["lineup_state"] = "not_released"

    candidates = 0
    strong_candidates = 0

    for item in analysed:

        n = html.escape

        block = [
            f"\n⚽ <b>{n(item['home'])} × "
            f"{n(item['away'])}</b> | "
            f"{n(item['league'])} | "
            f"{item['ko']} GMT "
            f"(بعد {item['minutes']}د)"
        ]

        if item["best"] is not None:

            block.append(
                f"النموذج: "
                f"1={item['p_home'] if item['p_home'] is not None else '؟'}% "
                f"X={item['p_draw'] if item['p_draw'] is not None else '؟'}% "
                f"2={item['p_away'] if item['p_away'] is not None else '؟'}% "
                f"→ الأقوى {item['side']} "
                f"({item['best']}%) "
                f"{'✅' if item['model_ok'] else '❌'}"
            )

            block.append(
                f"الفورمة: "
                f"{n(item['home'])} "
                f"{n(item['form_home'] or '؟')} | "
                f"{n(item['away'])} "
                f"{n(item['form_away'] or '؟')} "
                f"{'✅' if item['form_ok'] else '⚠️'}"
            )

        else:
            block.append(
                "النموذج: غير متوفر ❌ "
                "(لا اختلاق أرقام)"
            )

        if item["lineup_state"] == "confirmed":
            lineup_text = "✅ صادرة — راجع الغيابات بنفسك"

        elif item["lineup_state"] == "not_released":
            lineup_text = "⏳ لم تصدر بعد"

        elif item["lineup_state"] == "api_error":
            lineup_text = "⚠️ تعذر التحقق بسبب خطأ API"

        elif item["model_ok"] and item["form_ok"]:
            lineup_text = (
                "⏭️ لم تُفحص — خارج أفضل مرشحين التشكيلات"
            )

        else:
            lineup_text = "— لم تُفحص (لم يجتز الشروط الأولية)"

        block.append(f"التشكيلات: {lineup_text}")

        if item["advice"]:
            block.append(
                f"نصيحة النموذج: {n(item['advice'])}"
            )

        if (
            item["model_ok"]
            and item["form_ok"]
            and item["lineups_ok"]
        ):

            verdict = (
                "🟢 مرشح قوي — أكمل الإجماع الثلاثي "
                "والتحقق اليدوي"
            )

            candidates += 1
            strong_candidates += 1

        elif item["model_ok"]:

            verdict = (
                "🟡 مشروط — يلزم التحقق من الفورمة "
                "أو التشكيلات"
            )

            candidates += 1

        else:
            verdict = "⛔ Pass"

        block.append(
            f"<b>القرار: {verdict}</b>"
        )

        lines.append("\n".join(block))

    if not soon:
        lines.append(
            f"\nلا توجد مباريات تبدأ خلال "
            f"{WIN_LO}–{WIN_HI} دقيقة."
        )

    elif not selected:
        lines.append(
            "\nلم يتم تحليل مباريات إضافية "
            "بسبب حد استهلاك API."
        )

    if fixtures_failed:
        lines.append(
            "\n⚠️ تعذر جلب بيانات يوم واحد على الأقل؛ "
            "النتائج قد تكون غير مكتملة."
        )

    lines.append(
        f"\n🧾 محللون: {len(analysed)} "
        f"| مرشحون: {candidates} "
        f"| مرشحون أقوياء: {strong_candidates}."
    )

    lines.append(
        f"API: {_api_calls} طلبات "
        f"| أخطاء: {_api_errors} "
        f"| المتبقي اليومي: "
        f"{_api_quota_daily or 'غير متاح'} "
        f"| المتبقي للدقيقة: "
        f"{_api_quota_minute or 'غير متاح'}."
    )

    lines.append(
        "لا اعتماد 5/5 آلياً — "
        "الإجماع والغيابات تُستكمل يدوياً."
    )

    tg("\n".join(lines))


if __name__ == "__main__":
    main()
        
