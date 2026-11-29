# -*- coding: utf-8 -*-
"""
DAMOUN MATRIX RADAR — public-source edition
- Scans not-started fixtures on the current UTC date.
- Maximum 30 fixtures analysed.
- Hard limit: 50 API-Football requests per run, including fixtures.
- Only publishes Over 2.5 (>=90%) and Home/Away win (>=85%).
- Public website pages only; no paid APIs, no fabricated probabilities.
"""

import os
import re
import sys
import time
import html
import json
import logging
import unicodedata
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

API_BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY", "").strip()
TG_TOKEN = os.getenv("TG_TOKEN", "").strip()
TG_CHAT = os.getenv("TG_CHAT", "").strip()

MAX_ANALYSES = 30
MAX_API_REQUESTS = 50
MIN_OVER25 = 90.0
MIN_WIN = 85.0

REQUEST_TIMEOUT = 22
API_DELAY = 0.35
WEB_DELAY = 0.8
CACHE_DIR = Path(os.getenv("MATRIX_CACHE_DIR", ".matrix_cache"))
CACHE_FILE = CACHE_DIR / "api_cache.json"
FIXTURES_TTL = 8 * 60 * 60
PREDICTION_TTL = 4 * 60 * 60
UTC_TODAY = datetime.now(timezone.utc).date().isoformat()

# Public pages only. A source is marked unavailable if the page cannot be read.
SOURCES = {
    "RueDesJoueurs": "https://www.ruedesjoueurs.com/pronostics/foot.html",
    "EaglePredict": "https://eaglepredict.com/today-football-predictions",
    "SportyTrader": "https://www.sportytrader.com/en/betting-tips/football/",
    "BetMines": "https://betmines.com/predictions",
    "Forebet": "https://www.forebet.com/en/football-tips-and-predictions-for-today",
    "FootyStats": "https://footystats.org/predictions",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; DAMOUN-MATRIX/2.0; +https://github.com/)",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
}
session = requests.Session()
session.headers.update(HEADERS)
api_session = requests.Session()
api_session.headers.update({
    "x-apisports-key": API_KEY,
    "Accept": "application/json",
    "User-Agent": "DAMOUN-MATRIX/2.0",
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


def cache_get(key: str, ttl: int) -> Optional[Dict[str, Any]]:
    item = API_CACHE.get(key)
    if not isinstance(item, dict):
        return None
    if time.time() - float(item.get("saved_at", 0)) > ttl:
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
        self.cache_misses = 0

    @property
    def remaining(self) -> int:
        return max(0, self.maximum - self.used)

    def get(self, endpoint: str, params: Dict[str, Any], cache_ttl: int = 0) -> Optional[Dict[str, Any]]:
        cache_key = endpoint + "?" + json.dumps(params, sort_keys=True, ensure_ascii=False)
        if cache_ttl:
            cached = cache_get(cache_key, cache_ttl)
            if cached is not None:
                self.cache_hits += 1
                logging.info("API cache HIT: %s", endpoint)
                return cached
            self.cache_misses += 1
        if self.remaining <= 0:
            logging.warning("API-Football request budget exhausted.")
            return None
        self.used += 1
        try:
            response = api_session.get(
                f"{API_BASE}/{endpoint}", params=params, timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()
            data = response.json()
            if data.get("errors"):
                logging.error("API-Football error: %s", data.get("errors"))
                return None
            if cache_ttl:
                cache_put(cache_key, data)
            return data
        except (requests.RequestException, ValueError) as exc:
            logging.error("API-Football request failed (%s): %s", endpoint, exc)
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


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.lower().replace("&", " and ")
    # Preserve decimal points, percent signs and plus signs for market evidence.
    value = re.sub(r"[^a-z0-9.%+]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def team_aliases(name: str) -> List[str]:
    base = normalize(name)
    aliases = {base}
    # Keep full name and a conservative token phrase; avoid one-letter tokens.
    words = [w for w in base.split() if len(w) > 2 and w not in {
        "fc", "cf", "sc", "ac", "club", "the", "city", "united"
    }]
    if len(words) >= 2:
        aliases.add(" ".join(words))
    if words:
        aliases.add(words[-1])
    return [x for x in aliases if len(x) >= 4]


def probability(value: Any) -> Optional[float]:
    if value is None:
        return None
    match = re.search(r"(?<!\d)(\d{1,3}(?:[.,]\d+)?)\s*%", str(value))
    if not match:
        # API-Football sometimes returns a numeric percentage without %.
        try:
            n = float(str(value).strip())
            return n if 0 <= n <= 100 else None
        except (TypeError, ValueError):
            return None
    try:
        n = float(match.group(1).replace(",", "."))
        return n if 0 <= n <= 100 else None
    except ValueError:
        return None


def fetch_public_sources() -> Dict[str, Dict[str, Any]]:
    """Fetch public pages with requests, then a normal headless browser fallback.
    Does not attempt to defeat CAPTCHAs, paywalls, logins or access controls.
    """
    results: Dict[str, Dict[str, Any]] = {}
    browser = None
    playwright = None
    for name, url in SOURCES.items():
        item: Dict[str, Any] = {"ok": False, "text": "", "url": url,
                                "method": "requests", "status": "unavailable"}
        try:
            r = session.get(url, timeout=REQUEST_TIMEOUT)
            item["http_status"] = r.status_code
            item["final_url"] = r.url
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            # Include JSON-LD text as well as visible text; do not treat scripts as instructions.
            jsonld = " ".join(tag.get_text(" ", strip=True) for tag in soup.find_all(
                "script", attrs={"type": "application/ld+json"}))
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            visible = soup.get_text(" ", strip=True)
            text_value = re.sub(r"\s+", " ", visible + " " + jsonld).strip()
            if len(text_value) < 120:
                raise RuntimeError("HTTP 200 but page text is too short (likely JS shell)")
            item.update(ok=True, text=text_value, status="page_loaded", method="requests")
        except Exception as req_exc:
            item["requests_error"] = f"{type(req_exc).__name__}: {req_exc}"
            # Browser fallback for JS-rendered pages or ordinary request failures.
            try:
                if browser is None:
                    from playwright.sync_api import sync_playwright
                    playwright = sync_playwright().start()
                    browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(user_agent=HEADERS["User-Agent"])
                response = page.goto(url, wait_until="domcontentloaded", timeout=35000)
                item["browser_http_status"] = response.status if response else None
                page.wait_for_timeout(1800)
                title = (page.title() or "").lower()
                body = page.locator("body").inner_text(timeout=10000)
                body = re.sub(r"\s+", " ", body).strip()
                page.close()
                challenge_terms = ("verify you are human", "checking your browser", "captcha",
                                   "access denied", "unusual traffic")
                if any(term in (title + " " + body[:1200]).lower() for term in challenge_terms):
                    item.update(status="blocked_or_challenge", method="playwright",
                                browser_error="Site presented an anti-bot/access challenge")
                elif len(body) >= 120:
                    item.update(ok=True, text=body, status="page_loaded", method="playwright")
                else:
                    item.update(status="empty_page", method="playwright",
                                browser_error="Rendered page contained insufficient text")
            except Exception as browser_exc:
                item.update(status="browser_failed", method="playwright",
                            browser_error=f"{type(browser_exc).__name__}: {browser_exc}")
        results[name] = item
        logging.info("Source %s status=%s method=%s chars=%s", name,
                     item.get("status"), item.get("method"), len(item.get("text", "")))
        time.sleep(WEB_DELAY)
    if browser is not None:
        try:
            browser.close()
            playwright.stop()
        except Exception:
            pass
    return results



def find_match_snippets(page_text: str, home: str, away: str) -> List[str]:
    """Find local text windows containing both team names; no match-name guessing."""
    text = normalize(page_text)
    h_aliases = team_aliases(home)
    a_aliases = team_aliases(away)
    hits = []
    # Work on normalized text; retain nearby context for evidence extraction.
    for ha in h_aliases:
        hp = text.find(ha)
        if hp < 0:
            continue
        for aa in a_aliases:
            ap = text.find(aa, max(0, hp - 700))
            if ap < 0:
                ap = text.find(aa, hp + len(ha))
            if ap >= 0 and abs(ap - hp) <= 1200:
                lo = max(0, min(hp, ap) - 180)
                hi = min(len(text), max(hp, ap) + 260)
                hits.append(text[lo:hi])
    # Deduplicate snippets.
    return list(dict.fromkeys(hits))[:3]


def probability_near_market(snippet: str, market_pattern: str) -> Optional[float]:
    """Require a percentage explicitly labelled as probability or adjacent to the market."""
    match = re.search(market_pattern, snippet, re.I)
    if not match:
        return None
    tail = snippet[match.end():match.end() + 85]
    labelled = re.search(
        r"(?:probability|chance|confidence|probabilit[eé]|probabilidad|probabilidade)"
        r"[^0-9%]{0,24}(\d{1,3}(?:[.,]\d+)?\s*%)", tail, re.I
    )
    if labelled:
        return probability(labelled.group(1))
    # Some sites place the market and its probability side by side without a label.
    adjacent = re.match(r"[\s:|–—-]{0,8}(\d{1,3}(?:[.,]\d+)?\s*%)", tail)
    return probability(adjacent.group(1)) if adjacent else None


def source_evidence(source_data: Dict[str, Dict[str, Any]],
                    home: str, away: str) -> Dict[str, List[Dict[str, Any]]]:
    evidence = {"over25": [], "winner": []}
    for source, item in source_data.items():
        if not item.get("ok"):
            continue
        snippets = find_match_snippets(item.get("text", ""), home, away)
        item["matched_fixtures"] = item.get("matched_fixtures", 0) + (1 if snippets else 0)
        for snippet in snippets:
            over = bool(re.search(
                r"(over\s*2[.,]5|over\s+2\s+5|plus\s+de\s*2[.,]5|plus de 2 5|\+\s*2[.,]5|more than 2[.,]5)",
                snippet
            ))
            if over:
                market_pattern = r"(over\s*2[.,]5|over\s+2\s+5|plus\s*de\s*2[.,]5|plus de 2 5|\+\s*2[.,]5|more than 2[.,]5)"
                pct = probability_near_market(snippet, market_pattern)
                item["over_tips_extracted"] = item.get("over_tips_extracted", 0) + 1
                evidence["over25"].append({
                    "source": source, "tip": "Over 2.5", "probability": pct,
                    "snippet": snippet[:260]
                })
            # Directional winner tips are evidence only, never converted into %.
            home_n, away_n = normalize(home), normalize(away)
            if re.search(r"(win|winner|to win|victory|victoire|gagne|s impose|straight win)", snippet):
                if any(alias in snippet for alias in team_aliases(home)):
                    item["winner_tips_extracted"] = item.get("winner_tips_extracted", 0) + 1
                    evidence["winner"].append({
                        "source": source, "tip": "HOME", "probability": None,
                        "snippet": snippet[:260]
                    })
                elif any(alias in snippet for alias in team_aliases(away)):
                    item["winner_tips_extracted"] = item.get("winner_tips_extracted", 0) + 1
                    evidence["winner"].append({
                        "source": source, "tip": "AWAY", "probability": None,
                        "snippet": snippet[:260]
                    })
    return evidence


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


def api_market_data(pred: Dict[str, Any], fixture: Dict[str, Any]) -> Dict[str, Any]:
    pct = pred.get("percent") if isinstance(pred.get("percent"), dict) else {}
    hp = probability(pct.get("home"))
    dp = probability(pct.get("draw"))
    ap = probability(pct.get("away"))
    home_id = path(fixture, "teams", "home", "id")
    away_id = path(fixture, "teams", "away", "id")
    winner_id = path(pred, "winner", "id")
    win_side, win_pct = None, None
    if winner_id == home_id and hp is not None:
        win_side, win_pct = "HOME", hp
    elif winner_id == away_id and ap is not None:
        win_side, win_pct = "AWAY", ap
    elif hp is not None and ap is not None:
        if hp > ap:
            win_side, win_pct = "HOME", hp
        elif ap > hp:
            win_side, win_pct = "AWAY", ap
    under_over = str(pred.get("under_over") or "")
    over_tip = bool(re.search(r"over\s*2[.,]5|\+\s*2[.,]5", under_over, re.I))
    return {
        "home_pct": hp, "draw_pct": dp, "away_pct": ap,
        "winner_side": win_side, "winner_pct": win_pct,
        "over_tip": over_tip, "under_over": under_over,
        "advice": pred.get("advice"),
    }


def mean(values: List[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def evaluate(fixture: Dict[str, Any], pred: Dict[str, Any],
             evidence: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    home = path(fixture, "teams", "home", "name") or "Home"
    away = path(fixture, "teams", "away", "name") or "Away"
    api = api_market_data(pred, fixture)

    # Over 2.5: API-Football provides a directional tip, not a numeric probability.
    over_values = [
        e["probability"] for e in evidence["over25"]
        if e.get("probability") is not None
    ]
    over_score = mean(over_values)
    over_sources = sorted({e["source"] for e in evidence["over25"]})
    over_pass = over_score is not None and over_score >= MIN_OVER25

    # Match winner: API-Football's published home/away probability is numeric.
    # Public site tips are corroboration only unless they publish a clear numeric
    # probability for the selected side (generic parser deliberately does not guess).
    win_side = api["winner_side"]
    win_score = api["winner_pct"]
    winner_tips = evidence["winner"]
    supporting = sorted({
        e["source"] for e in winner_tips if e.get("tip") == win_side
    }) if win_side else []
    opposing = sorted({
        e["source"] for e in winner_tips if e.get("tip") != win_side
    }) if win_side else []
    win_pass = (
        win_side in ("HOME", "AWAY")
        and win_score is not None
        and win_score >= MIN_WIN
        and not opposing
    )

    return {
        "home": home, "away": away, "api": api,
        "over_score": over_score, "over_sources": over_sources,
        "over_pass": over_pass,
        "win_side": win_side, "win_score": win_score,
        "winner_support": supporting, "winner_opposition": opposing,
        "win_pass": win_pass,
        "over_evidence": evidence["over25"],
    }


def pct_text(v: Optional[float]) -> str:
    return f"{v:.1f}%" if v is not None else "غير متوفر"


def market_message(fixture: Dict[str, Any], result: Dict[str, Any]) -> Optional[str]:
    home, away = clean(result["home"]), clean(result["away"])
    league = clean(path(fixture, "league", "name") or "بطولة غير محددة")
    country = clean(path(fixture, "league", "country") or "")
    lines = [
        "━━━━━━━━━━━━━━━━━━━━",
        f"⚽ <b>{home} × {away}</b>",
        f"🏆 {league} | {country}",
        f"🕒 {kickoff(fixture)}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    picks = []
    if result["over_pass"]:
        sources = ", ".join(result["over_sources"]) or "غير محدد"
        picks.append(
            f"⚽ <b>أكثر من 2.5 هدف: {pct_text(result['over_score'])}</b>\n"
            f"المصادر ذات النسبة الرقمية: {clean(sources)}"
        )
    if result["win_pass"]:
        side = "فوز صاحب الأرض (1)" if result["win_side"] == "HOME" else "فوز الضيف (2)"
        support = ", ".join(result["winner_support"]) or "لا توجد توصيات اتجاهية داعمة"
        picks.append(
            f"🏆 <b>{side}: {pct_text(result['win_score'])}</b>\n"
            f"توصيات داعمة: {clean(support)}"
        )
    if not picks:
        return None
    lines.extend(picks)
    lines.append("ℹ️ النسب المنشورة/المتاحة ليست ضماناً للنتيجة.")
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
        "🔎 فحص مباريات اليوم التي لم تنطلق بعد.\n"
        f"🎯 الحد الأقصى للتحليل: {MAX_ANALYSES} مباراة\n"
        f"🔢 سقف API-Football: {MAX_API_REQUESTS} طلباً إجمالاً\n"
        "🎯 الأسواق: Over 2.5 (90%) و فوز صاحب الأرض/الضيف (85%).\n"
        "🛡️ منع اختلاق النسب والبيانات مفعّل."
    )

    # Public pages are fetched once per run; a failed page is explicitly unavailable.
    sources = fetch_public_sources()
    fixtures = get_fixtures(budget)
    if fixtures is None:
        tg_send("⛔ تعذر جلب المباريات من API-Football. لم يتم إصدار توقعات.")
        sys.exit(1)

    candidates = [f for f in fixtures if is_upcoming_today(f)]
    candidates.sort(key=lambda f: path(f, "fixture", "date") or "")

    unavailable = [name for name, data in sources.items() if not data.get("ok")]
    results, analysed, no_prediction = [], 0, 0
    cached_or_fetched_attempts = 0

    # Continue through the full fixture list until 30 usable prediction records
    # have been analysed or the 50-request API budget is exhausted.
    for fixture in candidates:
        if analysed >= MAX_ANALYSES:
            break
        fid = path(fixture, "fixture", "id")
        cache_key = "predictions?" + json.dumps({"fixture": fid}, sort_keys=True)
        has_fresh_cache = cache_get(cache_key, PREDICTION_TTL) is not None
        if budget.remaining <= 0 and not has_fresh_cache:
            continue
        pred = get_prediction(budget, fid)
        cached_or_fetched_attempts += 1
        if pred is None:
            no_prediction += 1
            time.sleep(API_DELAY)
            continue
        analysed += 1
        home = path(fixture, "teams", "home", "name") or ""
        away = path(fixture, "teams", "away", "name") or ""
        evidence = source_evidence(sources, home, away)
        result = evaluate(fixture, pred, evidence)
        message = market_message(fixture, result)
        if message:
            results.append(message)
        time.sleep(API_DELAY)

    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    over_count = sum("أكثر من 2.5 هدف" in r for r in results)
    win_count = sum(("فوز صاحب الأرض" in r or "فوز الضيف" in r) for r in results)
    summary = [
        "🛰️ <b>DAMOUN MATRIX — التقرير النهائي</b>",
        f"📅 {UTC_TODAY} UTC",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📡 مباريات API-Football المسترجعة: {len(fixtures)}",
        f"🔎 المباريات القادمة اليوم: {len(candidates)}",
        f"🎯 الحد الأقصى للتحليل: {MAX_ANALYSES}",
        f"📊 مباريات حلّلها API: {analysed}",
        f"⚠️ مباريات بلا بيانات توقع API: {no_prediction}",
        f"⚽ اختيارات Over 2.5 المقبولة: {over_count}",
        f"🏆 اختيارات فوز فريق المقبولة: {win_count}",
        f"🔢 طلبات API-Football الجديدة: {budget.used}/{MAX_API_REQUESTS}",
        f"♻️ بيانات أُعيد استعمالها من Cache: {budget.cache_hits}",
        f"⏱️ مدة التنفيذ: {elapsed/60:.1f} دقيقة",
        "━━━━━━━━━━━━━━━━━━━━",
        "📚 المصادر العامة التي تمت قراءتها:",
    ]
    for name, data in sources.items():
        status = "تم تحميل الصفحة" if data.get("ok") else data.get("status", "غير متاح")
        method = data.get("method", "-")
        code = data.get("browser_http_status", data.get("http_status"))
        detail = f" | HTTP {code}" if code else ""
        summary.append(f"• {name}: {status} ({method}){detail}")
        if data.get("ok"):
            summary.append(
                f"  مباريات طابقتها: {data.get('matched_fixtures', 0)} | "
                f"توصيات Over 2.5: {data.get('over_tips_extracted', 0)} | "
                f"توصيات فوز: {data.get('winner_tips_extracted', 0)}"
            )
        if not data.get("ok"):
            reason = data.get("browser_error") or data.get("requests_error") or "سبب غير محدد"
            summary.append(f"  السبب: {str(reason)[:180]}")
    pages_with_text = sum(1 for x in sources.values() if x.get("ok"))
    summary.extend([
        f"🌐 صفحات المواقع المحمّلة فعلياً: {pages_with_text}/6 (لا يعني ذلك بالضرورة استخراج توقعات)",
        "━━━━━━━━━━━━━━━━━━━━",
        "📌 API-Football لا يقدم نسبة رقمية مباشرة لسوق Over 2.5؛ لذلك لا نحول اختياره النصي إلى نسبة.",
        "📌 توصيات المواقع الاتجاهية لا تُحوّل إلى نسب مئوية.",
        "📌 نسب المواقع تُحتسب فقط إذا ظهرت رقمياً بجوار سوق المباراة.",
        "📌 تعذر الوصول إلى أي موقع لا يعني أنه أعطى توصية مؤيدة أو معارضة.",
        "📌 عتبات 90% و85% شروط انتقاء وليست ضماناً أو معدل دقة مثبتاً.",
    ])
    if unavailable:
        summary.append("⚠️ مواقع تعذر الوصول إليها: " + ", ".join(unavailable))
    if not results:
        summary.append("📭 لم تظهر اختيارات تستوفي الشروط الرقمية المحددة في هذه الجولة.")
    tg_send("\n".join(summary))
    for message in results:
        tg_send(message)
        time.sleep(0.7)
    save_api_cache()
    logging.info("Finished. API calls: %s/%s", budget.used, MAX_API_REQUESTS)


if __name__ == "__main__":
    main()
# -*- coding: utf-8 -*-
"""
DAMOUN MATRIX RADAR — public-source edition
- Scans not-started fixtures on the current UTC date.
- Maximum 30 fixtures analysed.
- Hard limit: 50 API-Football requests per run, including fixtures.
- Only publishes Over 2.5 (>=90%) and Home/Away win (>=85%).
- Public website pages only; no paid APIs, no fabricated probabilities.
"""

import os
import re
import sys
import time
import html
import json
import logging
import unicodedata
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

API_BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY", "").strip()
TG_TOKEN = os.getenv("TG_TOKEN", "").strip()
TG_CHAT = os.getenv("TG_CHAT", "").strip()

MAX_ANALYSES = 30
MAX_API_REQUESTS = 50
MIN_OVER25 = 90.0
MIN_WIN = 85.0

REQUEST_TIMEOUT = 22
API_DELAY = 0.35
WEB_DELAY = 0.8
CACHE_DIR = Path(os.getenv("MATRIX_CACHE_DIR", ".matrix_cache"))
CACHE_FILE = CACHE_DIR / "api_cache.json"
FIXTURES_TTL = 8 * 60 * 60
PREDICTION_TTL = 4 * 60 * 60
UTC_TODAY = datetime.now(timezone.utc).date().isoformat()

# Public pages only. A source is marked unavailable if the page cannot be read.
SOURCES = {
    "RueDesJoueurs": "https://www.ruedesjoueurs.com/pronostics/foot.html",
    "EaglePredict": "https://eaglepredict.com/today-football-predictions",
    "SportyTrader": "https://www.sportytrader.com/en/betting-tips/football/",
    "BetMines": "https://betmines.com/predictions",
    "Forebet": "https://www.forebet.com/en/football-tips-and-predictions-for-today",
    "FootyStats": "https://footystats.org/predictions",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; DAMOUN-MATRIX/2.0; +https://github.com/)",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
}
session = requests.Session()
session.headers.update(HEADERS)
api_session = requests.Session()
api_session.headers.update({
    "x-apisports-key": API_KEY,
    "Accept": "application/json",
    "User-Agent": "DAMOUN-MATRIX/2.0",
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


def cache_get(key: str, ttl: int) -> Optional[Dict[str, Any]]:
    item = API_CACHE.get(key)
    if not isinstance(item, dict):
        return None
    if time.time() - float(item.get("saved_at", 0)) > ttl:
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
        self.cache_misses = 0

    @property
    def remaining(self) -> int:
        return max(0, self.maximum - self.used)

    def get(self, endpoint: str, params: Dict[str, Any], cache_ttl: int = 0) -> Optional[Dict[str, Any]]:
        cache_key = endpoint + "?" + json.dumps(params, sort_keys=True, ensure_ascii=False)
        if cache_ttl:
            cached = cache_get(cache_key, cache_ttl)
            if cached is not None:
                self.cache_hits += 1
                logging.info("API cache HIT: %s", endpoint)
                return cached
            self.cache_misses += 1
        if self.remaining <= 0:
            logging.warning("API-Football request budget exhausted.")
            return None
        self.used += 1
        try:
            response = api_session.get(
                f"{API_BASE}/{endpoint}", params=params, timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()
            data = response.json()
            if data.get("errors"):
                logging.error("API-Football error: %s", data.get("errors"))
                return None
            if cache_ttl:
                cache_put(cache_key, data)
            return data
        except (requests.RequestException, ValueError) as exc:
            logging.error("API-Football request failed (%s): %s", endpoint, exc)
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


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.lower().replace("&", " and ")
    # Preserve decimal points, percent signs and plus signs for market evidence.
    value = re.sub(r"[^a-z0-9.%+]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def team_aliases(name: str) -> List[str]:
    base = normalize(name)
    aliases = {base}
    # Keep full name and a conservative token phrase; avoid one-letter tokens.
    words = [w for w in base.split() if len(w) > 2 and w not in {
        "fc", "cf", "sc", "ac", "club", "the", "city", "united"
    }]
    if len(words) >= 2:
        aliases.add(" ".join(words))
    if words:
        aliases.add(words[-1])
    return [x for x in aliases if len(x) >= 4]


def probability(value: Any) -> Optional[float]:
    if value is None:
        return None
    match = re.search(r"(?<!\d)(\d{1,3}(?:[.,]\d+)?)\s*%", str(value))
    if not match:
        # API-Football sometimes returns a numeric percentage without %.
        try:
            n = float(str(value).strip())
            return n if 0 <= n <= 100 else None
        except (TypeError, ValueError):
            return None
    try:
        n = float(match.group(1).replace(",", "."))
        return n if 0 <= n <= 100 else None
    except ValueError:
        return None


def fetch_public_sources() -> Dict[str, Dict[str, Any]]:
    """Fetch public pages with requests, then a normal headless browser fallback.
    Does not attempt to defeat CAPTCHAs, paywalls, logins or access controls.
    """
    results: Dict[str, Dict[str, Any]] = {}
    browser = None
    playwright = None
    for name, url in SOURCES.items():
        item: Dict[str, Any] = {"ok": False, "text": "", "url": url,
                                "method": "requests", "status": "unavailable"}
        try:
            r = session.get(url, timeout=REQUEST_TIMEOUT)
            item["http_status"] = r.status_code
            item["final_url"] = r.url
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            # Include JSON-LD text as well as visible text; do not treat scripts as instructions.
            jsonld = " ".join(tag.get_text(" ", strip=True) for tag in soup.find_all(
                "script", attrs={"type": "application/ld+json"}))
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            visible = soup.get_text(" ", strip=True)
            text_value = re.sub(r"\s+", " ", visible + " " + jsonld).strip()
            if len(text_value) < 120:
                raise RuntimeError("HTTP 200 but page text is too short (likely JS shell)")
            item.update(ok=True, text=text_value, status="page_loaded", method="requests")
        except Exception as req_exc:
            item["requests_error"] = f"{type(req_exc).__name__}: {req_exc}"
            # Browser fallback for JS-rendered pages or ordinary request failures.
            try:
                if browser is None:
                    from playwright.sync_api import sync_playwright
                    playwright = sync_playwright().start()
                    browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(user_agent=HEADERS["User-Agent"])
                response = page.goto(url, wait_until="domcontentloaded", timeout=35000)
                item["browser_http_status"] = response.status if response else None
                page.wait_for_timeout(1800)
                title = (page.title() or "").lower()
                body = page.locator("body").inner_text(timeout=10000)
                body = re.sub(r"\s+", " ", body).strip()
                page.close()
                challenge_terms = ("verify you are human", "checking your browser", "captcha",
                                   "access denied", "unusual traffic")
                if any(term in (title + " " + body[:1200]).lower() for term in challenge_terms):
                    item.update(status="blocked_or_challenge", method="playwright",
                                browser_error="Site presented an anti-bot/access challenge")
                elif len(body) >= 120:
                    item.update(ok=True, text=body, status="page_loaded", method="playwright")
                else:
                    item.update(status="empty_page", method="playwright",
                                browser_error="Rendered page contained insufficient text")
            except Exception as browser_exc:
                item.update(status="browser_failed", method="playwright",
                            browser_error=f"{type(browser_exc).__name__}: {browser_exc}")
        results[name] = item
        logging.info("Source %s status=%s method=%s chars=%s", name,
                     item.get("status"), item.get("method"), len(item.get("text", "")))
        time.sleep(WEB_DELAY)
    if browser is not None:
        try:
            browser.close()
            playwright.stop()
        except Exception:
            pass
    return results



def find_match_snippets(page_text: str, home: str, away: str) -> List[str]:
    """Find local text windows containing both team names; no match-name guessing."""
    text = normalize(page_text)
    h_aliases = team_aliases(home)
    a_aliases = team_aliases(away)
    hits = []
    # Work on normalized text; retain nearby context for evidence extraction.
    for ha in h_aliases:
        hp = text.find(ha)
        if hp < 0:
            continue
        for aa in a_aliases:
            ap = text.find(aa, max(0, hp - 700))
            if ap < 0:
                ap = text.find(aa, hp + len(ha))
            if ap >= 0 and abs(ap - hp) <= 1200:
                lo = max(0, min(hp, ap) - 180)
                hi = min(len(text), max(hp, ap) + 260)
                hits.append(text[lo:hi])
    # Deduplicate snippets.
    return list(dict.fromkeys(hits))[:3]


def probability_near_market(snippet: str, market_pattern: str) -> Optional[float]:
    """Require a percentage explicitly labelled as probability or adjacent to the market."""
    match = re.search(market_pattern, snippet, re.I)
    if not match:
        return None
    tail = snippet[match.end():match.end() + 85]
    labelled = re.search(
        r"(?:probability|chance|confidence|probabilit[eé]|probabilidad|probabilidade)"
        r"[^0-9%]{0,24}(\d{1,3}(?:[.,]\d+)?\s*%)", tail, re.I
    )
    if labelled:
        return probability(labelled.group(1))
    # Some sites place the market and its probability side by side without a label.
    adjacent = re.match(r"[\s:|–—-]{0,8}(\d{1,3}(?:[.,]\d+)?\s*%)", tail)
    return probability(adjacent.group(1)) if adjacent else None


def source_evidence(source_data: Dict[str, Dict[str, Any]],
                    home: str, away: str) -> Dict[str, List[Dict[str, Any]]]:
    evidence = {"over25": [], "winner": []}
    for source, item in source_data.items():
        if not item.get("ok"):
            continue
        snippets = find_match_snippets(item.get("text", ""), home, away)
        item["matched_fixtures"] = item.get("matched_fixtures", 0) + (1 if snippets else 0)
        for snippet in snippets:
            over = bool(re.search(
                r"(over\s*2[.,]5|over\s+2\s+5|plus\s+de\s*2[.,]5|plus de 2 5|\+\s*2[.,]5|more than 2[.,]5)",
                snippet
            ))
            if over:
                market_pattern = r"(over\s*2[.,]5|over\s+2\s+5|plus\s*de\s*2[.,]5|plus de 2 5|\+\s*2[.,]5|more than 2[.,]5)"
                pct = probability_near_market(snippet, market_pattern)
                item["over_tips_extracted"] = item.get("over_tips_extracted", 0) + 1
                evidence["over25"].append({
                    "source": source, "tip": "Over 2.5", "probability": pct,
                    "snippet": snippet[:260]
                })
            # Directional winner tips are evidence only, never converted into %.
            home_n, away_n = normalize(home), normalize(away)
            if re.search(r"(win|winner|to win|victory|victoire|gagne|s impose|straight win)", snippet):
                if any(alias in snippet for alias in team_aliases(home)):
                    item["winner_tips_extracted"] = item.get("winner_tips_extracted", 0) + 1
                    evidence["winner"].append({
                        "source": source, "tip": "HOME", "probability": None,
                        "snippet": snippet[:260]
                    })
                elif any(alias in snippet for alias in team_aliases(away)):
                    item["winner_tips_extracted"] = item.get("winner_tips_extracted", 0) + 1
                    evidence["winner"].append({
                        "source": source, "tip": "AWAY", "probability": None,
                        "snippet": snippet[:260]
                    })
    return evidence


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


def api_market_data(pred: Dict[str, Any], fixture: Dict[str, Any]) -> Dict[str, Any]:
    pct = pred.get("percent") if isinstance(pred.get("percent"), dict) else {}
    hp = probability(pct.get("home"))
    dp = probability(pct.get("draw"))
    ap = probability(pct.get("away"))
    home_id = path(fixture, "teams", "home", "id")
    away_id = path(fixture, "teams", "away", "id")
    winner_id = path(pred, "winner", "id")
    win_side, win_pct = None, None
    if winner_id == home_id and hp is not None:
        win_side, win_pct = "HOME", hp
    elif winner_id == away_id and ap is not None:
        win_side, win_pct = "AWAY", ap
    elif hp is not None and ap is not None:
        if hp > ap:
            win_side, win_pct = "HOME", hp
        elif ap > hp:
            win_side, win_pct = "AWAY", ap
    under_over = str(pred.get("under_over") or "")
    over_tip = bool(re.search(r"over\s*2[.,]5|\+\s*2[.,]5", under_over, re.I))
    return {
        "home_pct": hp, "draw_pct": dp, "away_pct": ap,
        "winner_side": win_side, "winner_pct": win_pct,
        "over_tip": over_tip, "under_over": under_over,
        "advice": pred.get("advice"),
    }


def mean(values: List[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def evaluate(fixture: Dict[str, Any], pred: Dict[str, Any],
             evidence: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    home = path(fixture, "teams", "home", "name") or "Home"
    away = path(fixture, "teams", "away", "name") or "Away"
    api = api_market_data(pred, fixture)

    # Over 2.5: API-Football provides a directional tip, not a numeric probability.
    over_values = [
        e["probability"] for e in evidence["over25"]
        if e.get("probability") is not None
    ]
    over_score = mean(over_values)
    over_sources = sorted({e["source"] for e in evidence["over25"]})
    over_pass = over_score is not None and over_score >= MIN_OVER25

    # Match winner: API-Football's published home/away probability is numeric.
    # Public site tips are corroboration only unless they publish a clear numeric
    # probability for the selected side (generic parser deliberately does not guess).
    win_side = api["winner_side"]
    win_score = api["winner_pct"]
    winner_tips = evidence["winner"]
    supporting = sorted({
        e["source"] for e in winner_tips if e.get("tip") == win_side
    }) if win_side else []
    opposing = sorted({
        e["source"] for e in winner_tips if e.get("tip") != win_side
    }) if win_side else []
    win_pass = (
        win_side in ("HOME", "AWAY")
        and win_score is not None
        and win_score >= MIN_WIN
        and not opposing
    )

    return {
        "home": home, "away": away, "api": api,
        "over_score": over_score, "over_sources": over_sources,
        "over_pass": over_pass,
        "win_side": win_side, "win_score": win_score,
        "winner_support": supporting, "winner_opposition": opposing,
        "win_pass": win_pass,
        "over_evidence": evidence["over25"],
    }


def pct_text(v: Optional[float]) -> str:
    return f"{v:.1f}%" if v is not None else "غير متوفر"


def market_message(fixture: Dict[str, Any], result: Dict[str, Any]) -> Optional[str]:
    home, away = clean(result["home"]), clean(result["away"])
    league = clean(path(fixture, "league", "name") or "بطولة غير محددة")
    country = clean(path(fixture, "league", "country") or "")
    lines = [
        "━━━━━━━━━━━━━━━━━━━━",
        f"⚽ <b>{home}
