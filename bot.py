# -*- coding: utf-8 -*-
"""
DAMOUN MATRIX RADAR — API-Football Exclusive Edition
- Scans not-started fixtures on the current UTC date strictly AFTER current UTC time.
- Distributes analysis attempts across remaining kickoff hours (round-robin).
- Prioritizes high-signal opportunities (Over 2.5 Goals & Home/Away Win, excluding Draw).
- Maximum 30 fixtures analysed; hard limit of 100 new API-Football requests per run.
- Displays API prediction strength as provided without fabricating percentages.
- Falls back to cached fixtures and cached predictions when live fetch fails or quota is reached.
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
from typing import Any, Dict, List, Optional, Tuple

import requests

API_BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY", "").strip()
TG_TOKEN = os.getenv("TG_TOKEN", "").strip()
TG_CHAT = os.getenv("TG_CHAT", "").strip()

MAX_ANALYSES = 30
MAX_API_REQUESTS = 100
REQUEST_TIMEOUT = 22
API_DELAY = 0.35

CACHE_DIR = Path(os.getenv("MATRIX_CACHE_DIR", ".matrix_cache"))
CACHE_FILE = CACHE_DIR / "api_cache.json"
FIXTURES_TTL = 8 * 60 * 60
PREDICTION_TTL = 4 * 60 * 60

api_session = requests.Session()
api_session.headers.update({
    "x-apisports-key": API_KEY,
    "Accept": "application/json",
    "User-Agent": "DAMOUN-MATRIX/3.4",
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

        if cache_ttl:
            cached = cache_get(cache_key, cache_ttl, allow_stale=False)
            if cached is not None:
                self.cache_hits += 1
                logging.info("API cache HIT (fresh): %s", endpoint)
                return cached

        if self.remaining <= 0 or self.quota_exhausted:
            stale = cache_get(cache_key, cache_ttl, allow_stale=True)
            if stale is not None:
                self.stale_fallbacks += 1
                logging.info("API quota/budget reached -> using STALE cache fallback: %s", endpoint)
                return stale
            return None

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
    today_str = datetime.now(timezone.utc).date().isoformat()
    params = {"date": today_str, "timezone": "UTC"}
    logging.info("Fetching fixtures for %s UTC", today_str)

    data = budget.get("fixtures", params, cache_ttl=FIXTURES_TTL)
    if isinstance(data, dict) and isinstance(data.get("response"), list):
        return data.get("response", [])

    # Fallback: use latest saved fixtures entry from cache if today's live request fails
    best_item: Optional[Dict[str, Any]] = None
    best_saved_at = -1.0
    for key, item in API_CACHE.items():
        if key.startswith("fixtures?") and isinstance(item, dict) and isinstance(item.get("data"), dict):
            resp = item["data"].get("response")
            if isinstance(resp, list):
                saved_at = float(item.get("saved_at", 0))
                if saved_at >= best_saved_at:
                    best_saved_at = saved_at
                    best_item = item

    if best_item is not None:
        budget.stale_fallbacks += 1
        logging.info("Using last saved fixtures cache fallback (saved_at=%s)", best_saved_at)
        return best_item["data"].get("response", [])

    return None


def get_prediction(budget: ApiBudget, fixture_id: int) -> Optional[Dict[str, Any]]:
    data = budget.get("predictions", {"fixture": fixture_id}, cache_ttl=PREDICTION_TTL)
    if not data:
        return None
    rows = data.get("response", [])
    return rows[0] if rows else None


def parse_kickoff_utc(fixture: Dict[str, Any]) -> Optional[datetime]:
    date_s = path(fixture, "fixture", "date")
    if not date_s:
        return None
    try:
        return datetime.fromisoformat(date_s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None


def is_upcoming_today(fixture: Dict[str, Any], now_utc: datetime) -> bool:
    status = path(fixture, "fixture", "status", "short")
    if status != "NS":
        return False
    dt = parse_kickoff_utc(fixture)
    if dt is None:
        return False
    today_str = now_utc.date().isoformat()
    return dt.date().isoformat() == today_str and dt > now_utc


def kickoff(fixture: Dict[str, Any]) -> str:
    dt = parse_kickoff_utc(fixture)
    if dt is None:
        return "N/A"
    return dt.strftime("%H:%M GMT")


def fixture_priority_key(fixture: Dict[str, Any]) -> Tuple[int, str]:
    league_name = str(path(fixture, "league", "name") or "").lower()
    is_friendly_or_youth = any(k in league_name for k in ("friendlies", "friendly", "u19", "u21", "u23", "women"))
    dt = parse_kickoff_utc(fixture)
    iso_s = dt.isoformat() if dt else ""
    return (1 if is_friendly_or_youth else 0, iso_s)


def distribute_across_hours(fixtures: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for f in fixtures:
        dt = parse_kickoff_utc(f)
        hour_key = dt.strftime("%H") if dt else "99"
        buckets.setdefault(hour_key, []).append(f)

    ordered_hours = sorted(buckets.keys())
    for hk in ordered_hours:
        buckets[hk].sort(key=fixture_priority_key)

    interleaved: List[Dict[str, Any]] = []
    idx = 0
    while True:
        added_in_round = False
        for hk in ordered_hours:
            if idx < len(buckets[hk]):
                interleaved.append(buckets[hk][idx])
                added_in_round = True
        if not added_in_round:
            break
        idx += 1
    return interleaved


def parse_raw_strength(val: Any) -> Optional[float]:
    if val is None:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)", str(val))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def evaluate_high_chance_prediction(fixture: Dict[str, Any], pred_wrapper: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    home_name = path(fixture, "teams", "home", "name") or "Home"
    away_name = path(fixture, "teams", "away", "name") or "Away"
    home_id = path(fixture, "teams", "home", "id")
    away_id = path(fixture, "teams", "away", "id")

    pred = pred_wrapper.get("predictions") if isinstance(pred_wrapper.get("predictions"), dict) else pred_wrapper
    if not isinstance(pred, dict):
        return None

    advice = str(pred.get("advice") or "").strip()
    under_over = str(pred.get("under_over") or "").strip()
    win_or_draw = pred.get("win_or_draw")
    winner_id = path(pred, "winner", "id")
    winner_name = str(path(pred, "winner", "name") or "").strip()
    winner_comment = str(path(pred, "winner", "comment") or "").strip()

    pct = pred.get("percent") if isinstance(pred.get("percent"), dict) else {}
    home_str_raw = str(pct.get("home") or "").strip()
    draw_str_raw = str(pct.get("draw") or "").strip()
    away_str_raw = str(pct.get("away") or "").strip()

    over_pass = bool(re.search(r"(?:^|\s|\+)(?:over\s*)?2[.,]5(?:\s|$)", under_over, re.I)) and (
        "under" not in under_over.lower() and "-" not in under_over
    )

    is_draw_prediction = (
        win_or_draw is True
        or "draw" in advice.lower()
        or "or" in advice.lower()
        or "double chance" in advice.lower()
        or "draw" in winner_comment.lower()
    )

    win_side = None
    win_strength_text = ""
    win_strength_num: Optional[float] = None

    if not is_draw_prediction:
        if winner_id == home_id:
            win_side = "HOME"
            win_strength_text = home_str_raw
            win_strength_num = parse_raw_strength(home_str_raw)
        elif winner_id == away_id:
            win_side = "AWAY"
            win_strength_text = away_str_raw
            win_strength_num = parse_raw_strength(away_str_raw)

    win_pass = win_side in ("HOME", "AWAY")

    if not (over_pass or win_pass):
        return None

    rank_value = win_strength_num if win_strength_num is not None else (50.0 if over_pass else 0.0)

    return {
        "home": home_name,
        "away": away_name,
        "over_pass": over_pass,
        "under_over": under_over,
        "win_pass": win_pass,
        "win_side": win_side,
        "winner_name": winner_name,
        "win_strength_text": win_strength_text,
        "winner_comment": winner_comment,
        "advice": advice,
        "raw_percent": f"1: {home_str_raw or '-'} | X: {draw_str_raw or '-'} | 2: {away_str_raw or '-'}"
        if any([home_str_raw, draw_str_raw, away_str_raw]) else "",
        "rank_value": rank_value,
    }


def format_message(fixture: Dict[str, Any], item: Dict[str, Any]) -> str:
    home = clean(item["home"])
    away = clean(item["away"])
    league = clean(path(fixture, "league", "name") or "بطولة غير محددة")
    country = clean(path(fixture, "league", "country") or "")

    lines = [
        "━━━━━━━━━━━━━━━━━━━━",
        f"⚽ <b>{home} × {away}</b>",
        f"🏆 {league} | {country}",
        f"🕒 {kickoff(fixture)}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    if item["over_pass"]:
        lines.append(f"⚽ <b>Over 2.5 Goals</b> (توقع API: {clean(item['under_over'])})")

    if item["win_pass"]:
        side_label = f"فوز المضيف ({home})" if item["win_side"] == "HOME" else f"فوز الضيف ({away})"
        strength_part = f" | قوة التوقع (API): {clean(item['win_strength_text'])}" if item["win_strength_text"] else ""
        comment_part = f" ({clean(item['winner_comment'])})" if item["winner_comment"] else ""
        lines.append(f"🏆 <b>{side_label}</b>{strength_part}{comment_part}")

    if item["advice"]:
        lines.append(f"📌 نصيحة API-Football: {clean(item['advice'])}")
    if item["raw_percent"]:
        lines.append(f"📊 مؤشر التوزيع (API): {clean(item['raw_percent'])}")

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
        f"📅 التاريخ: {started.date().isoformat()} UTC | الساعة: {started.strftime('%H:%M')} UTC\n"
        "⚙️ المصدر: API-Football حصرياً\n"
        "🕒 توزيع المحاولات عبر الساعات المتبقية + استهداف الحظوظ الأعلى\n"
        f"🎯 الحد الأقصى للتحليل: {MAX_ANALYSES} مباراة | سقف الطلبات: {MAX_API_REQUESTS}\n"
        "📌 الأسواق: Over 2.5 Goals و فوز أحد الفريقين (بدون تعادل)."
    )

    fixtures = get_fixtures(budget)
    if fixtures is None:
        tg_send("⛔ تعذر جلب المباريات من API-Football ولا توجد بيانات محفوظة صالحة.")
        sys.exit(1)

    now_utc = datetime.now(timezone.utc)
    upcoming = [f for f in fixtures if is_upcoming_today(f, now_utc)]
    candidates = distribute_across_hours(upcoming)

    collected: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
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
                continue
            time.sleep(API_DELAY)
            continue

        analysed += 1
        evaluated = evaluate_high_chance_prediction(fixture, pred)
        if evaluated is not None:
            collected.append((fixture, evaluated))

        if budget.used > 0 and not budget.quota_exhausted:
            time.sleep(API_DELAY)

    collected.sort(key=lambda pair: pair[1]["rank_value"], reverse=True)
    messages = [format_message(fx, ev) for fx, ev in collected]

    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    over_count = sum(1 for _, ev in collected if ev["over_pass"])
    win_count = sum(1 for _, ev in collected if ev["win_pass"])

    summary = [
        "🛰️ <b>DAMOUN MATRIX — التقرير النهائي</b>",
        f"📅 {started.date().isoformat()} UTC (بعد {started.strftime('%H:%M')} UTC)",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📡 مباريات اليوم في الجدول: {len(fixtures)}",
        f"🔎 المباريات القادمة بعد الآن: {len(upcoming)}",
        f"📊 مباريات تم تحليلها (موزعة على الساعات): {analysed}/{MAX_ANALYSES}",
        f"⚠️ مباريات بلا بيانات كافية من API: {no_prediction}",
        f"⚽ اختيارات Over 2.5 Goals: {over_count}",
        f"🏆 اختيارات فوز فريق (بدون تعادل): {win_count}",
        f"🔢 طلبات API الجديدة المستهلكة: {budget.used}/{MAX_API_REQUESTS}",
        f"♻️ بيانات حديثة أُعيد استعمالها (Cache): {budget.cache_hits}",
        f"🗄️ بيانات احتياطية عند نفاد الرصيد (Fallback): {budget.stale_fallbacks}",
        f"⏱️ مدة التنفيذ: {elapsed:.1f} ثانية",
        "━━━━━━━━━━━━━━━━━━━━",
        "📌 التوقعات مبنية حصرياً على API-Football مع توزيع المحاولات عبر الساعات وترتيب الحظوظ الأعلى.",
    ]

    if budget.quota_exhausted or budget.remaining == 0:
        summary.append("⚠️ تنبيه: تم بلوغ حد الطلبات، واستُخدمت آخر البيانات المحفوظة المتاحة.")

    if not messages:
        summary.append("📭 لم تظهر اختيارات Over 2.5 أو فوز صريح في المحاولات الموزعة حالياً.")

    tg_send("\n".join(summary))

    for message in messages:
        tg_send(message)
        time.sleep(0.7)

    save_api_cache()
    logging.info(
        "Finished. New API calls: %s/%s | Cache hits: %s | Stale fallbacks: %s",
        budget.used, MAX_API_REQUESTS, budget.cache_hits, budget.stale_fallbacks
    )


if __name__ == "__main__":
    main()
