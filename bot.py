"""Watchlist-Bot: schickt News und eine Tageszusammenfassung zu deinen Werten per Telegram.

MODE=news     -> neue Meldungen seit dem letzten Lauf melden (alle 20 Minuten)
MODE=summary  -> Morgen-Ueberblick mit Kurs in Euro und Analysten-Meinung

Keine Anlageberatung: Der Bot gibt nur wieder, was Analysten und Nachrichten sagen.
"""
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

try:
    from zoneinfo import ZoneInfo
    BER = ZoneInfo("Europe/Berlin")
except Exception:
    BER = dt.timezone(dt.timedelta(hours=1))

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
MODE = (os.environ.get("MODE") or "news").strip()
DRY = os.environ.get("DRY_RUN") == "1"
STATE_FILE = "state/state.json"
UA = {"User-Agent": "Mozilla/5.0 (watchlist-bot)"}
WL = json.load(open("watchlist.json", encoding="utf-8"))
NOW = dt.datetime.now(dt.timezone.utc)
HINWEIS = "<i>Keine Anlageberatung. Das sind Meinungen von Analysten und Nachrichten, die Entscheidung liegt bei dir.</i>"


# ---------- Hilfsfunktionen ----------
def esc(s):
    return html.escape(str(s or ""), quote=False)


def de(v, d=2):
    s = f"{v:,.{d}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def pct(v):
    return ("+" if v > 0 else "") + de(v, 1) + " %"


def load_state():
    try:
        return json.load(open(STATE_FILE, encoding="utf-8"))
    except Exception:
        return {"seen": {}, "ready": False}


def save_state(s):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    json.dump(s, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False)


def chunks(text, limit=3900):
    parts, cur = [], ""
    for block in text.split("\n\n"):
        if len(cur) + len(block) + 2 > limit and cur:
            parts.append(cur)
            cur = ""
        cur = (cur + "\n\n" + block) if cur else block
    if cur:
        parts.append(cur)
    return parts


def send(text):
    for part in chunks(text):
        if DRY:
            print("----- TELEGRAM -----\n" + part)
            continue
        data = urllib.parse.urlencode({
            "chat_id": CHAT, "text": part, "parse_mode": "HTML",
            "disable_web_page_preview": "true"}).encode()
        for _ in range(3):
            try:
                req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data)
                urllib.request.urlopen(req, timeout=20).read()
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "ignore")
                if e.code == 429:
                    try:
                        wait = json.loads(body)["parameters"]["retry_after"]
                    except Exception:
                        wait = 5
                    time.sleep(wait + 1)
                    continue
                print("Telegram-Fehler", e.code, body[:200], file=sys.stderr)
                break
            except Exception as e:
                print("Telegram-Fehler", e, file=sys.stderr)
                time.sleep(3)
        time.sleep(1)


# ---------- News (Google News, deutsch) ----------
def google_news(query, days=2):
    q = urllib.parse.quote(f"{query} when:{days}d")
    url = f"https://news.google.com/rss/search?q={q}&hl=de&gl=DE&ceid=DE:de"
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20).read()
        root = ET.fromstring(raw)
    except Exception as e:
        print("News-Fehler", query, e, file=sys.stderr)
        return []
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            pub = email.utils.parsedate_to_datetime(it.findtext("pubDate"))
        except Exception:
            pub = None
        link = it.findtext("link") or ""
        out.append({"id": hashlib.sha1(title.lower().encode()).hexdigest()[:16],
                    "title": title, "src": src, "link": link, "pub": pub})
    out.sort(key=lambda x: x["pub"] or NOW, reverse=True)
    return out


def run_news():
    st = load_state()
    first = not st.get("ready")
    blocks, sent_titles = [], set()
    for w in WL:
        items = google_news(w["news"])
        seen = st["seen"].setdefault(w["name"], [])
        new = []
        for it in items:
            if it["id"] in seen:
                continue
            seen.append(it["id"])
            fresh = it["pub"] and (NOW - it["pub"]) < dt.timedelta(hours=6)
            if not first and fresh and it["title"] not in sent_titles:
                new.append(it)
                sent_titles.add(it["title"])
        st["seen"][w["name"]] = seen[-300:]
        if new:
            lines = [f"<b>{esc(w['name'])}</b>"]
            for it in new[:3]:
                zeit = it["pub"].astimezone(BER).strftime("%H:%M")
                lines.append(f"• {esc(it['title'])} ({esc(it['src'])}, {zeit}) <a href=\"{html.escape(it['link'], quote=True)}\">lesen</a>")
            blocks.append("\n".join(lines))
        time.sleep(0.5)
    if first:
        st["ready"] = True
        send("✅ <b>Watchlist-Bot läuft.</b>\nIch melde dir ab jetzt neue Nachrichten zu deinen "
             f"{len(WL)} Werten (Prüfung etwa alle 20 Minuten) und schicke jeden Morgen eine Übersicht.\n\n" + HINWEIS)
    elif blocks:
        send("📰 <b>Neue Meldungen</b>\n\n" + "\n\n".join(blocks))
    save_state(st)


# ---------- Tageszusammenfassung (Yahoo Finance) ----------
REC = {"strong_buy": "Starkes Kaufen", "buy": "Kaufen", "hold": "Halten",
       "underperform": "Eher verkaufen", "sell": "Verkaufen"}


def run_summary():
    import yfinance as yf

    def last(sym):
        try:
            fi = yf.Ticker(sym).fast_info
            return float(fi["last_price"])
        except Exception:
            return None

    fx = {"EUR": 1.0, "USD": last("EURUSD=X"), "HKD": last("EURHKD=X")}

    def eur(v, cur):
        r = fx.get(cur)
        return v / r if (v is not None and r) else None

    rows, up, down = [], 0, 0
    for w in WL:
        line = [f"<b>{esc(w['name'])}</b>"]
        sym = w.get("yahoo")
        if sym:
            try:
                t = yf.Ticker(sym)
                fi = t.fast_info
                cur = (fi["currency"] or "USD").upper()
                price, prev = float(fi["last_price"]), float(fi["previous_close"])
                chg = (price / prev - 1) * 100 if prev else 0
                up += chg > 0
                down += chg < 0
                p_eur = eur(price, cur)
                kurs = f"{de(p_eur)} €" if p_eur else f"{de(price)} {cur}"
                if w["name"].startswith("WTI"):
                    kurs = f"{de(price)} $ je Barrel"
                line[0] += f"  {kurs} ({pct(chg)})"
                info = {}
                is_stock = not (sym.endswith("-EUR") or "=" in sym or sym == "EUNL.DE")
                if is_stock:
                    try:
                        info = t.info or {}
                    except Exception:
                        info = {}
                rec, n = info.get("recommendationKey"), info.get("numberOfAnalystOpinions")
                tm = info.get("targetMeanPrice")
                if rec in REC and n:
                    a = f"Analysten: {REC[rec]} ({n} Meinungen)"
                    if tm:
                        t_eur = eur(tm, cur)
                        if t_eur and p_eur:
                            a += f", Ø-Kursziel {de(t_eur, 0 if t_eur >= 100 else 2)} € ({pct((t_eur / p_eur - 1) * 100)})"
                    line.append(a)
                elif is_stock:
                    line.append("Keine Analysten-Daten gefunden.")
                else:
                    line.append("Keine Analysten-Bewertung (Krypto, ETF oder Rohstoff).")
            except Exception as e:
                print("Kurs-Fehler", sym, e, file=sys.stderr)
                line.append("Kurs gerade nicht abrufbar.")
        else:
            line.append("Keine Kursdaten verfügbar, nur Nachrichten.")
        news = google_news(w["news"], days=1)[:1]
        if news:
            n0 = news[0]
            line.append(f"📰 {esc(n0['title'])} ({esc(n0['src'])}) <a href=\"{html.escape(n0['link'], quote=True)}\">lesen</a>")
        rows.append("\n".join(line))
        time.sleep(0.5)
    heute = NOW.astimezone(BER).strftime("%d.%m.%Y")
    kopf = f"☀️ <b>Guten Morgen! Deine Watchlist am {heute}</b>\n{up} im Plus, {down} im Minus (letzter Handelstag)."
    if fx.get("USD"):
        kopf += f"\nUmrechnung: 1 € = {de(fx['USD'], 4)} $"
    send(kopf + "\n\n" + "\n\n".join(rows) + "\n\n" + HINWEIS)


if __name__ == "__main__":
    if not DRY and (not TOKEN or not CHAT):
        sys.exit("TELEGRAM_TOKEN oder TELEGRAM_CHAT_ID fehlt (GitHub Secrets).")
    run_summary() if MODE == "summary" else run_news()
