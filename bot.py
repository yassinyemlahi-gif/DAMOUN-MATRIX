# -*- coding: utf-8 -*-
# MATRIX Radar v1 — hourly fixtures/lineups/model scanner -> Telegram
import os, html, time, datetime as dt, requests

TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT  = os.environ["TG_CHAT"]
API_KEY  = os.environ["API_FOOTBALL_KEY"]
API      = "https://v3.football.api-sports.io"
HDRS     = {"x-apisports-key": API_KEY}
NOW      = dt.datetime.now(dt.timezone.utc)
WIN_LO, WIN_HI = 40, 100
MODEL_MIN = 60

def tg(text):
    for chunk in [text[i:i+3800] for i in range(0, len(text), 3800)] or ["(empty)"]:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT, "text": chunk, "parse_mode": "HTML",
                  "disable_web_page_preview": True}, timeout=30)

def api(path, **params):
    try:
        r = requests.get(API + path, headers=HDRS, params=params, timeout=30)
        r.raise_for_status()
        return r.json().get("response", []) or []
    except Exception as e:
        print("API error", path, e); return []

def pct(s):
    try: return int(str(s).replace("%", "").strip())
    except Exception: return None

def kickoff(f):
    return dt.datetime.fromisoformat(f["fixture"]["date"].replace("Z", "+00:00"))

def main():
    day = NOW.strftime("%Y-%m-%d")
    fixtures = api("/fixtures", date=day, timezone="UTC")
    if NOW.hour >= 23:
        fixtures += api("/fixtures", date=(NOW + dt.timedelta(days=1)).strftime("%Y-%m-%d"), timezone="UTC")
    soon = []
    for f in fixtures:
        mins = (kickoff(f) - NOW).total_seconds() / 60.0
        if WIN_LO <= mins <= WIN_HI and f["fixture"]["status"]["short"] in ("NS", "TBD"):
            soon.append((f, int(mins)))
    soon.sort(key=lambda x: x[1])
    lines = [f"🛰️ <b>MATRIX Radar</b> — {NOW.strftime('%H:%M')} GMT | {day}",
             f"فحص {len(fixtures)} مباراة اليوم، {len(soon)} تبدأ خلال 40–100 دقيقة:"]
    candidates = 0
    for f, mins in soon[:12]:
        fid = f["fixture"]["id"]
        home, away = f["teams"]["home"]["name"], f["teams"]["away"]["name"]
        league, ko = f["league"]["name"], kickoff(f).strftime("%H:%M")
        pred = api("/predictions", fixture=fid); time.sleep(0.4)
        line = api("/fixtures/lineups", fixture=fid); time.sleep(0.4)
        p_home = p_draw = p_away = None; advice = ""; form_h = form_a = ""
        if pred:
            p = pred[0]["predictions"]
            p_home, p_draw, p_away = pct(p["percent"]["home"]), pct(p["percent"]["draw"]), pct(p["percent"]["away"])
            advice = p.get("advice", "")
            form_h = (pred[0]["teams"]["home"].get("last_5") or {}).get("form", "") or ""
            form_a = (pred[0]["teams"]["away"].get("last_5") or {}).get("form", "") or ""
        side = best = None
        if p_home is not None:
            side, best = max((("1", p_home), ("X", p_draw or 0), ("2", p_away or 0)), key=lambda t: t[1])
        lineups_ok = len(line) >= 2 and all(len(t.get("startXI", [])) >= 11 for t in line)
        form_ok = (side == "1" and form_h.count("W") >= 3) or (side == "2" and form_a.count("W") >= 3)
        c1 = best is not None and best >= MODEL_MIN
        verdict = "⛔ Pass"
        if c1 and lineups_ok and form_ok:
            verdict = "🟢 مرشح قوي — أكمل الإجماع الثلاثي"; candidates += 1
        elif c1:
            verdict = "🟡 مشروط — " + ("التشكيلات لم تصدر بعد" if not lineups_ok else "فورمة غير متسقة"); candidates += 1
        n = html.escape
        block = [f"\n⚽ <b>{n(home)} × {n(away)}</b> | {n(league)} | {ko} GMT (بعد {mins}د)"]
        if best is not None:
            block.append(f"النموذج: 1={p_home}% X={p_draw}% 2={p_away}% → الأقوى {side} ({best}%) {'✅' if c1 else '❌ <60%'}")
            block.append(f"الفورمة: {n(home)} {form_h or '؟'} | {n(away)} {form_a or '؟'} {'✅' if form_ok else '⚠️'}")
        else:
            block.append("النموذج: غير متوفر ❌ (لا اختلاق أرقام)")
        block.append(f"التشكيلات: {'✅ صادرة — راجع الغيابات بنفسك' if lineups_ok else '⏳ لم تصدر'}")
        if advice: block.append(f"نصيحة النموذج: {n(advice)}")
        block.append(f"<b>القرار: {verdict}</b>")
        lines.append("\n".join(block))
    if not soon: lines.append("\nلا مباريات تبدأ خلال 40–100 دقيقة ⇒ لا إجراء هذه الساعة.")
    lines.append(f"\n🧾 مرشحون: {candidates} | لا اعتماد 5/5 آلياً — الإجماع والغيابات تُستكمل يدوياً.")
    tg("\n".join(lines))

if __name__ == "__main__":
    main()
