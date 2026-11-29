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


class ApiBudget:
    def __init__(self, maximum: int):
        self.maximum = maximum
        self.used = 0

    @property
    def remaining(self) -> int:
        return max(0, self.maximum - self.used)

    def get(self, endpoint: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if self.remaining <= 0:
            logging.warning("API-Football request budget exhausted.")
            return None
        self.used += 1
        try:
            response = api_session.get(
                f"{API_BASE}/{endpoint}", params=params, timeout=REQUEST_TIMEOUT
            )
            if response.status_code == 429:
                logging.error("API-Football rate limit reached.")
                return None
            response.raise_for_status()
            data = response.json()
            if data.get("errors"):
                logging.error("API-Football error: %s", data.get("errors"))
                return None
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
    value = re.sub(r"[^a-z0-9]+", " ", value)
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
    results = {}
    for name, url in SOURCES.items():
        try:
            r = session.get(url, timeout=REQUEST_TIMEOUT)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
            results[name] = {"ok": bool(text), "text": text, "url": url}
            logging.info("Public source %s: %s chars", name, len(text))
        except requests.RequestException as exc:
            logging.warning("Public source unavailable %s: %s", name, exc)
            results[name] = {"ok": False, "text": "", "url": url, "error": str(exc)}
        time.sleep(WEB_DELAY)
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


def source_evidence(source_data: Dict[str, Dict[str, Any]],
                    home: str, away: str) -> Dict[str, List[Dict[str, Any]]]:
    evidence = {"over25": [], "winner": []}
    for source, item in source_data.items():
        if not item.get("ok"):
            continue
        snippets = find_match_snippets(item.get("text", ""), home, away)
        for snippet in snippets:
            over = bool(re.search(
                r"(over\s*2[.,]5|over\s+2\s+5|plus\s+de\s*2[.,]5|plus de 2 5|\+\s*2[.,]5|more than 2[.,]5)",
                snippet
            ))
            if over:
                pct = probability(snippet)
                evidence["over25"].append({
                    "source": source, "tip": "Over 2.5", "probability": pct,
                    "snippet": snippet[:260]
                })
            # Directional winner tips are evidence only, never converted into %.
            home_n, away_n = normalize(home), normalize(away)
            if re.search(r"(win|winner|to win|victory|victoire|gagne|s impose|straight win)", snippet):
                if any(alias in snippet for alias in team_aliases(home)):
                    evidence["winner"].append({
                        "source": source, "tip": "HOME", "probability": None,
                        "snippet": snippet[:260]
                    })
                elif any(alias in snippet for alias in team_aliases(away)):
                    evidence["winner"].append({
                        "source": source, "tip": "AWAY", "probability": None,
                        "snippet": snippet[:260]
                    })
    return evidence


def get_fixtures(budget: ApiBudget) -> Optional[List[Dict[str, Any]]]:
    logging.info("Fetching fixtures for %s UTC", UTC_TODAY)
    data = budget.get("fixtures", {"date": UTC_TODAY, "timezone": "UTC"})
    if data is None:
        return None
    return data.get("response", [])


def get_prediction(budget: ApiBudget, fixture_id: int) -> Optional[Dict[str, Any]]:
    data = budget.get("predictions", {"fixture": fixture_id})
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
    selected = candidates[:MAX_ANALYSES]

    unavailable = [name for name, data in sources.items() if not data.get("ok")]
    results, analysed, no_prediction = [], 0, 0

    for fixture in selected:
        if budget.remaining <= 0:
            break
        fid = path(fixture, "fixture", "id")
        pred = get_prediction(budget, fid)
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
        f"🔢 طلبات API-Football المستعملة: {budget.used}/{MAX_API_REQUESTS}",
        f"⏱️ مدة التنفيذ: {elapsed/60:.1f} دقيقة",
        "━━━━━━━━━━━━━━━━━━━━",
        "📚 المصادر العامة التي تمت قراءتها:",
    ]
    for name, data in sources.items():
        status = "تم جلب الصفحة" if data.get("ok") else "غير متاح"
        summary.append(f"• {name}: {status}")
    summary.extend([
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
    logging.info("Finished. API calls: %s/%s", budget.used, MAX_API_REQUESTS)


if __name__ == "__main__":
    main()
