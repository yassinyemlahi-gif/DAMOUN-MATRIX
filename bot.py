# -*- coding: utf-8 -*-
"""
DAMOUN MATRIX RADAR — API-Football Exclusive Edition
- Scans not-started fixtures on the current UTC date.
- Maximum 30 fixtures analysed.
- Hard limit: 50 new API-Football requests per run.
- Exclusive reliance on API-Football predictions (no external sites, no Playwright).
- Publishes only two markets: Over 2.5 Goals & Match Winner (Home/Away, no Draw).
- Automatically falls back to last cached data if API quota/budget is exhausted.
"""

import os
import re
import sys
import time
import html
import json
import logging
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

API_BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY", "").strip()
TG_TOKEN = os.getenv("TG_TOKEN", "").strip()
TG_CHAT = os.getenv("TG_CHAT", "").strip()

MAX_ANALYSES = 30
MAX_API_REQUESTS = 50
REQUEST_TIMEOUT = 22
API_DELAY = 0.35

CACHE_DIR = Path(os.getenv("MATRIX_CACHE_DIR", ".matrix_cache"))
CACHE_FILE = CACHE_DIR / "api_cache.json"
FIXTURES_TTL = 8 * 60 * 60
PREDICTION_TTL = 4 * 60 * 60
UTC_TODAY = datetime.now(timezone.utc).date().isoformat()

api_session = requests.Session()
api_session.headers.update({
    "x-apisports-key": API_KEY,
    "Accept": "application/json",
    "User-Agent": "DAMOUN-MATRIX/3.0",
})

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")


def load_api_cache() -> Dict[str, Any]:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if CACHE_FILE.exists():
            data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception as exc:
        logging.warning("Could not load API cache: %s", exc)
    return {}


API_CACHE = load_api_cache()


def save_api_cache() -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(API_CACHE, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CACHE_FILE)
    except Exception as exc:
        logging.error("Could not save API cache: %s", exc)


def cache_get(key: str, ttl: int, allow_stale: bool = False) -> Optional[Dict[str, Any]]:
    item = API_CACHE.get(key)
    if not isinstance(item, dict):
        return None
    age = time.time() - float(item.get("saved_at", 0))
    if not allow_stale and age > ttl:
        return None
    value = item.get("data")
    return value if isinstance(value, dict) else None


def cache_put(key: str, data: Dict[str, Any]) -> None:
    API_CACHE[key] = {"saved_at": time.time(), "data": data}
    save_api_cache()


class ApiBudget:
    def __init__(self, maximum: int):
        self.maximum = maximum
        self.used = 0
        self.cache_hits = 0
        self.stale_fallbacks = 0
        self.quota_exhausted = False

    @property
    def remaining(self) -> int:
        return max(0, self.maximum - self.used)

    def get(self, endpoint: str, params: Dict[str, Any], cache_ttl: int = 0) -> Optional[Dict[str, Any]]:
        cache_key = endpoint + "?" + json.dumps(params, sort_keys=True, ensure_ascii=False)
        
        # 1. Check fresh cache first to save API credits
        if cache_ttl:
            cached = cache_get(cache_key, cache_ttl, allow_stale=False)
            if cached is not None:
                self.cache_hits += 1
                logging.info("API cache HIT (fresh): %s", endpoint)
                return cached

        # 2. If run budget is exhausted or API daily quota is reached, fallback to last saved cache
        if self.remaining <= 0 or self.quota_exhausted:
            stale = cache_get(cache_key, cache_ttl, allow_stale=True)
            if stale is not None:
                self.stale_fallbacks += 1
                logging.info("API quota/budget reached -> using STALE cache fallback: %s", endpoint)
                return stale
            return None

        # 3. Perform new API request
        self.used += 1
        try:
            response = api_session.get(
                f"{API_BASE}/{endpoint}", params=params, timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()
            data = response.json()
            errors = data.get("errors")
            if errors:
                logging.error("API-Football error: %s", errors)
                err_str = str(errors).lower()
                if "requests" in err_str or "limit" in err_str or "quota" in err_str:
                    self.quota_exhausted = True
                # Fallback to last cached data on API error
                stale = cache_get(cache_key, cache_ttl, allow_stale=True)
                if stale is not None:
                    self.stale_fallbacks += 1
                    logging.info("API error -> using STALE cache fallback: %s", endpoint)
                    return stale
                return None

            if cache_ttl:
                cache_put(cache_key, data)
            return data
        except (requests.RequestException, ValueError) as exc:
            logging.error("API-Football request failed (%s): %s", endpoint, exc)
            stale = cache_get(cache_key, cache_ttl, allow_stale=True)
            if stale is not None:
                self.stale_fallbacks += 1
                return stale
            return None


def tg_send(message: str) -> bool:
    if not TG_TOKEN or not TG_CHAT:
        logging.error("Telegram credentials missing.")
        return False
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    chunks = []
    while message:
        if len(message) <= 3900:
            chunks.append(message)
            break
        pos = message.rfind("\n", 0, 3900)
        if pos < 1000:
            pos = 3900
        chunks.append(message[:pos])
        message = message[pos:].lstrip()
    ok = True
    for chunk in chunks:
        try:
            r = requests.post(url, json={
                "chat_id": TG_CHAT, "text": chunk, "parse_mode": "HTML",
                "disable_web_page_preview": True
            }, timeout=REQUEST_TIMEOUT)
            if r.status_code != 200:
                logging.error("Telegram error %s: %s", r.status_code, r.text[:300])
                ok = False
        except requests.RequestException as exc:
            logging.error("Telegram send failed: %s", exc)
            ok = False
    return ok


def path(data: Any, *keys: str) -> Any:
    cur = data
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def clean(value: Any) -> str:
    if value is None:
        return ""
    return html.escape(str(value).strip())


def get_fixtures(budget: ApiBudget) -> Optional[List[Dict[str, Any]]]:
    logging.info("Fetching fixtures for %s UTC", UTC_TODAY)
    data = budget.get("fixtures", {"date": UTC_TODAY, "timezone": "UTC"}, cache_ttl=FIXTURES_TTL)
    if data is None:
        return None
    return data.get("response", [])


def get_prediction(budget: ApiBudget, fixture_id: int) -> Optional[Dict[str, Any]]:
    data = budget.get("predictions", {"fixture": fixture_id}, cache_ttl=PREDICTION_TTL)
    if not data:
        return None
    rows = data.get("response", [])
    return rows[0] if rows else None


def is_upcoming_today(fixture: Dict[str, Any]) -> bool:
    status = path(fixture, "fixture", "status", "short")
    date_s = path(fixture, "fixture", "date")
    if status != "NS" or not date_s:
        return False
    try:
        dt = datetime.fromisoformat(date_s.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).date().isoformat() == UTC_TODAY
    except (ValueError, AttributeError):
        return False


def kickoff(fixture: Dict[str, Any]) -> str:
    raw = path(fixture, "fixture", "date")
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(
            timezone.utc
        ).strftime("%H:%M GMT")
    except (ValueError, AttributeError):
        return "N/A"


def evaluate_api_prediction(fixture: Dict[str, Any], pred_wrapper: Dict[str, Any]) -> Dict[str, Any]:
    """
    Evaluates strictly based on API-Football's own prediction fields:
    1. Over 2.5 Goals: checks 'under_over' for +2.5 or Over 2.5.
    2. Match Winner: checks 'winner' (Home or Away), strictly excluding Draw / Double Chance.
    Displays raw strength/advice provided by API without fabricating percentages.
    """
    home_name = path(fixture, "teams", "home", "name") or "Home"
    away_name = path(fixture, "teams", "away", "name") or "Away"
    home_id = path(fixture, "teams", "home", "id")
    away_id = path(fixture, "teams", "away", "id")

    pred = pred_wrapper.get("predictions") if isinstance(pred_wrapper.get("predictions"), dict) else pred_wrapper
    if not isinstance(pred, dict):
        return {"valid": False}

    advice = str(pred.get("advice") or "").strip()
    under_over = str(pred.get("under_over") or "").strip()
    win_or_draw = pred.get("win_or_draw")
    winner_id = path(pred, "winner", "id")
    winner_name = str(path(pred, "winner", "name") or "").strip()
    winner_comment = str(path(pred, "winner", "comment") or "").strip()

    pct = pred.get("percent") if isinstance(pred.get("percent"), dict) else {}
    home_strength = str(pct.get("home") or "").strip()
    draw_strength = str(pct.get("draw") or "").strip()
    away_strength = str(pct.get("away") or "").strip()

    # 1. Market: Over 2.5 Goals
    over_pass = bool(re.search(r"(?:^|\s|\+)(?:over\s*)?2[.,]5(?:\s|$)", under_over, re.I)) and (
        "under" not in under_over.lower() and "-" not in under_over
    )

    # 2. Market: Match Winner (Home or Away only, exclude Draw)
    is_draw_prediction = (
        win_or_draw is True
        or "draw" in advice.lower()
        or "or" in advice.lower()
        or "double chance" in advice.lower()
        or "draw" in winner_comment.lower()
    )

    win_side = None
    win_strength = None
    if not is_draw_prediction:
        if winner_id == home_id:
            win_side = "HOME"
            win_strength = home_strength
        elif winner_id == away_id:
            win_side = "AWAY"
            win_strength = away_strength

    win_pass = win_side in ("HOME", "AWAY")

    return {
        "valid": over_pass or win_pass,
        "home": home_name,
        "away": away_name,
        "over_pass": over_pass,
        "under_over": under_over,
        "win_pass": win_pass,
        "win_side": win_side,
        "winner_name": winner_name,
        "win_strength": win_strength,
        "winner_comment": winner_comment,
        "advice": advice,
        "raw_percent": f"1: {home_strength} | X: {draw_strength} | 2: {away_strength}" if any([home_strength, draw_strength, away_strength]) else ""
    }


def format_message(fixture: Dict[str, Any], res: Dict[str, Any]) -> Optional[str]:
    if not res.get("valid"):
        return None

    home = clean(res["home"])
    away = clean(res["away"])
    league = clean(path(fixture, "league", "name") or "بطولة غير محددة")
    country = clean(path(fixture, "league", "country") or "")

    lines = [
        "━━━━━━━━━━━━━━━━━━━━",
        f"⚽ <b>{home} × {away}</b>",
        f"🏆 {league} | {country}",
        f"🕒 {kickoff(fixture)}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    if res["over_pass"]:
        lines.append(f"⚽ <b>Over 2.5 Goals</b> (توقع API: {clean(res['under_over'])})")

    if res["win_pass"]:
        side_label = f"فوز المضيف ({home})" if res["win_side"] == "HOME" else f"فوز الضيف ({away})"
        strength_info = f" | قوة التوقع (API): {clean(res['win_strength'])}" if res["win_strength"] else ""
        comment_info = f" ({clean(res['winner_comment'])})" if res["winner_comment"] else ""
        lines.append(f"🏆 <b>{side_label}</b>{strength_info}{comment_info}")

    if res["advice"]:
        lines.append(f"📌 نصيحة API-Football: {clean(res['advice'])}")
    if res["raw_percent"]:
        lines.append(f"📊 مؤشر التوزيع (API): {clean(res['raw_percent'])}")

    return "\n".join(lines)


def main() -> None:
    if not API_KEY:
        tg_send("⛔ DAMOUN MATRIX: متغير API_FOOTBALL_KEY غير موجود في GitHub Secrets.")
        sys.exit(1)
    if not TG_TOKEN or not TG_CHAT:
        logging.error("TG_TOKEN or TG_CHAT missing.")
        sys.exit(1)

    started = datetime.now(timezone.utc)
    budget = ApiBudget(MAX_API_REQUESTS)

    tg_send(
        "🛰️ <b>DAMOUN MATRIX RADAR</b>\n"
        f"📅 التاريخ: {UTC_TODAY} UTC\n"
        "⚙️ المصدر: API-Football حصرياً\n"
        f"🎯 الحد الأقصى للتحليل: {MAX_ANALYSES} مباراة\n"
        f"🔢 سقف الطلبات الجديدة: {MAX_API_REQUESTS} طلباً\n"
        "📌 الأسواق: Over 2.5 Goals و فوز أحد الفريقين (بدون تعادل).\n"
        "♻️ نظام إعادة استعمال البيانات المحفوظة (Cache) مفعّل تلقائياً."
    )

    fixtures = get_fixtures(budget)
    if fixtures is None:
        tg_send("⛔ تعذر جلب المباريات من API-Football ولا توجد بيانات محفوظة صالحة.")
        sys.exit(1)

    candidates = [f for f in fixtures if is_upcoming_today(f)]
    candidates.sort(key=lambda f: path(f, "fixture", "date") or "")

    results: List[str] = []
    analysed = 0
    no_prediction = 0

    for fixture in candidates:
        if analysed >= MAX_ANALYSES:
            break

        fid = path(fixture, "fixture", "id")
        if not fid:
            continue

        pred = get_prediction(budget, fid)
        if pred is None:
            no_prediction += 1
            if budget.remaining <= 0 or budget.quota_exhausted:
                # Stop iterating uncached fixtures if budget is empty
                continue
            time.sleep(API_DELAY)
            continue

        analysed += 1
        evaluation = evaluate_api_prediction(fixture, pred)
        msg = format_message(fixture, evaluation)
        if msg:
            results.append(msg)

        if budget.used > 0 and not budget.quota_exhausted:
            time.sleep(API_DELAY)

    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    over_count = sum("Over 2.5 Goals" in r for r in results)
    win_count = sum(("فوز المضيف" in r or "فوز الضيف" in r) for r in results)

    summary = [
        "🛰️ <b>DAMOUN MATRIX — التقرير النهائي</b>",
        f"📅 {UTC_TODAY} UTC",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📡 مباريات اليوم في الجدول: {len(fixtures)}",
        f"🔎 المباريات القادمة (لم تبدأ): {len(candidates)}",
        f"📊 مباريات تم تحليلها: {analysed}/{MAX_ANALYSES}",
        f"⚠️ مباريات بلا بيانات كافية من API: {no_prediction}",
        f"⚽ اختيارات Over 2.5 Goals: {over_count}",
        f"🏆 اختيارات فوز فريق: {win_count}",
        f"🔢 طلبات API الجديدة المستهلكة: {budget.used}/{MAX_API_REQUESTS}",
        f"♻️ بيانات حديثة أُعيد استعمالها (Cache): {budget.cache_hits}",
        f"🗄️ بيانات احتياطية عند نفاد الرصيد (Fallback): {budget.stale_fallbacks}",
        f"⏱️ مدة التنفيذ: {elapsed:.1f} ثانية",
        "━━━━━━━━━━━━━━━━━━━━",
        "📌 التوقعات مبنية حصرياً على API-Football دون أي اختلاق لنسب مئوية.",
    ]

    if budget.quota_exhausted or budget.remaining == 0:
        summary.append("⚠️ تنبيه: تم بلوغ حد الطلبات، واستُخدمت آخر البيانات المحفوظة المتاحة.")

    if not results:
        summary.append("📭 لم تتوفر توقعات تطابق شروط السوقين في هذه الجولة.")

    tg_send("\n".join(summary))

    for message in results:
        tg_send(message)
        time.sleep(0.7)

    save_api_cache()
    logging.info(
        "Finished. New API calls: %s/%s | Cache hits: %s | Stale fallbacks: %s",
        budget.used, MAX_API_REQUESTS, budget.cache_hits, budget.stale_fallbacks
    )
if __name__ == "__main__":
    main()
