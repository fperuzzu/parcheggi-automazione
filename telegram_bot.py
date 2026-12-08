"""
ParkPulse Telegram Bot
t.me/parkpulse_it_bot

Comandi:
  /start    — benvenuto + menu
  /bologna  — snapshot Bologna
  /torino   — snapshot Torino
  /firenze  — snapshot Firenze
  /iscrivi  — iscrizione aggiornamento mattutino
  /disiscrivi — rimozione iscrizione
  /help     — aiuto

Deploy: python telegram_bot.py (polling)
Oppure lanciato da GitHub Actions per notifiche mattutine
"""

import os
import json
import requests
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
BASE_URL   = f"https://api.telegram.org/bot{BOT_TOKEN}"

# ─── Iscritti (file JSON su disco, in produzione usa Turso) ───
SUBSCRIBERS_FILE = "subscribers.json"

def load_subscribers():
    try:
        with open(SUBSCRIBERS_FILE) as f:
            return json.load(f)
    except Exception:
        return {}

def save_subscribers(subs):
    with open(SUBSCRIBERS_FILE, "w") as f:
        json.dump(subs, f)

# ─── Fetch dati parcheggi ───

def fetch_bologna():
    try:
        url = "https://opendata.comune.bologna.it/api/explore/v2.1/catalog/datasets/disponibilita-parcheggi-vigente/records?limit=50"
        r = requests.get(url, timeout=10)
        data = r.json().get("results", [])
        parcheggi = []
        for p in data:
            nome  = p.get("parcheggio", "—")
            lib   = int(p.get("posti_liberi") or 0)
            tot   = int(p.get("posti_totali") or 1)
            occ   = int((tot - lib) / tot * 100) if tot > 0 else 0
            parcheggi.append((nome, lib, tot, occ))
        return parcheggi
    except Exception:
        return []

def fetch_torino():
    try:
        url = "https://opendata.5t.torino.it/get_pk"
        r = requests.get(url, timeout=10)
        root = ET.fromstring(r.content)
        parcheggi = []
        # Cerca ParkingFacility con qualsiasi namespace
        for pk in root.iter():
            if pk.tag.endswith("ParkingFacility"):
                nome = pk.get("Name", "—")
                lib  = int(pk.get("Free") or 0)
                tot  = int(pk.get("Total") or 1)
                occ  = int((tot - lib) / tot * 100) if tot > 0 else 0
                parcheggi.append((nome, lib, tot, occ))
        return parcheggi[:15]
    except Exception as e:
        print(f"Errore fetch_torino: {e}")
        return []

def firenze_ferma(lista, max_ore=6):
    """True se la fonte di Firenze non si aggiorna da più di max_ore (campo UpdateDate fermo)."""
    from datetime import datetime as _dt, timezone as _tz
    date = []
    for f in lista or []:
        p = f.get("properties", f) if isinstance(f, dict) else {}
        try:
            date.append(_dt.fromisoformat(str(p.get("UpdateDate"))[:19]))
        except ValueError:
            pass
    if not date:
        return False
    return (_dt.now(_tz.utc).replace(tzinfo=None) - max(date)).total_seconds() / 3600 > max_ore



# Fonte Firenze aggiornata (dal 12/2026): open data del Comune, dati Firenze Parcheggi, CC-BY 4.0.
# Stessa logica di motore_db.py: capienza ufficiale (posti_disponibili), scarto dei dati fermi da > 6 ore.
FIRENZE_OD_API = ("https://data.comune.fi.it/datastore/api/package_show"
                  "?id=dati-in-tempo-reale-sui-posti-liberi-nei-parcheggi-di-firenze-posti-liberi")
FIRENZE_OD_GEOJSON = ("https://data.comune.fi.it/datastore/download.php"
                      "?id=6301&type=99&format=url&file_format=geojson&file_id=23101")


def firenze_opendata(timeout=15):
    """[(nome, liberi, totali, lat, lon)] dal GeoJSON aggiornato, [] se non disponibile o fermo."""
    from datetime import datetime as _d, timezone as _z
    from zoneinfo import ZoneInfo
    h = {"User-Agent": "Mozilla/5.0 (compatible; ParkPulseBot/2.0; +https://parkpulse.it)"}
    url = FIRENZE_OD_GEOJSON
    try:
        meta = requests.get(FIRENZE_OD_API, headers=h, timeout=timeout).json()
        url = next((r["url"] for r in (meta.get("result") or meta).get("resources") or []
                    if "geojson" in (r.get("format") or "").lower()), url)
    except Exception:
        pass
    try:
        data = requests.get(url, headers=h, timeout=timeout).json()
    except Exception:
        return []
    out, date = [], []
    for f in data.get("features") or []:
        p = f.get("properties") or {}
        c = (f.get("geometry") or {}).get("coordinates") or [None, None]
        try:
            date.append(_d.strptime(str(p.get("aggiornamento")), "%d-%m-%Y %H:%M")
                        .replace(tzinfo=ZoneInfo("Europe/Rome")).astimezone(_z.utc))
            lib, tot = int(p.get("posti_liberi")), int(p.get("posti_disponibili"))
        except (TypeError, ValueError):
            continue
        if p.get("nome") and tot > 0 and 0 <= lib <= tot:
            out.append((p["nome"], lib, tot, c[1], c[0]))
    if not date or (_d.now(_z.utc) - max(date)).total_seconds() > 6 * 3600:
        return []
    return out


def fetch_firenze():
    nuovi = firenze_opendata(timeout=10)
    if nuovi:
        return [(n, lib, tot, int((tot - lib) / tot * 100)) for n, lib, tot, _la, _lo in nuovi]
    try:   # riserva: vecchio file ParkFreeSpot (fermo dal 01/09/2026)
        url = "https://datastore.comune.fi.it/od/ParkFreeSpot.json"
        r = requests.get(url, timeout=10)
        data = r.json()
        if firenze_ferma(data):
            return []
        # Stesse capienze di motore_db.py / streamlit_app.py
        TOTALI = {
            "Parterre": 630, "Palazzo": 480, "Oltrarno": 392, "Fortezza": 650,
            "Santa Maria Novella": 600, "Careggi": 900, "Beccaria": 800, "Alberti": 540,
            "San Lorenzo": 165, "Ambrogio": 398, "Porta al Prato": 490, "Pieraccini": 800,
        }
        parcheggi = []
        for p in data:
            nome = p.get("Name", "—")
            lib  = int(p.get("FreeSpot") or 0)
            tot  = next((v for k, v in TOTALI.items() if k.lower() in nome.lower()), None)
            if tot is None or lib > tot:
                continue  # capienza sconosciuta: non inventiamo l'occupazione
            occ  = int((tot - lib) / tot * 100) if tot > 0 else 0
            parcheggi.append((nome, lib, tot, occ))
        return parcheggi
    except Exception:
        return []

FETCH_MAP = {
    "bologna": fetch_bologna,
    "torino":  fetch_torino,
    "firenze": fetch_firenze,
}

CITY_EMOJI = {"bologna": "🅱", "torino": "🔺", "firenze": "🌸"}

# ─── Formatta messaggio snapshot ───

def format_snapshot(city):
    parcheggi = FETCH_MAP[city]()
    if not parcheggi:
        return f"⚠️ Dati non disponibili per {city.title()} al momento."

    tot_lib = sum(p[1] for p in parcheggi)
    tot_tot = sum(p[2] for p in parcheggi)
    pct_glob = int((tot_tot - tot_lib) / tot_tot * 100) if tot_tot > 0 else 0
    ora = datetime.now(ZoneInfo("Europe/Rome")).strftime("%H:%M")

    status = "🟢" if pct_glob < 60 else "🟡" if pct_glob < 85 else "🔴"

    lines = [
        f"{CITY_EMOJI[city]} *ParkPulse — {city.title()}*",
        f"🕐 Aggiornato alle {ora}",
        f"",
        f"{status} *{tot_lib} posti liberi* su {tot_tot} totali ({pct_glob}% occupato)",
        f"",
        f"📍 *Dettaglio parcheggi:*",
    ]

    # Ordina per posti liberi decrescente
    for nome, lib, tot, occ in sorted(parcheggi, key=lambda x: x[1], reverse=True):
        em = "🟢" if occ < 60 else "🟡" if occ < 85 else "🔴"
        bar = "█" * int(occ / 10) + "░" * (10 - int(occ / 10))
        lines.append(f"{em} *{nome}*: {lib} liberi ({occ}%)")

    lines += [
        f"",
        f"🗺 [Posti liberi ora e mappa](https://parkpulse.it/{city}/) | "
        f"[Classifiche](https://parkpulse.it/osservatorio/)",
        f"",
        f"_Dati da API ufficiali — aggiornati ogni 15 min_",
    ]
    return "\n".join(lines)

# ─── Invio messaggio ───

def send_message(chat_id, text, parse_mode="Markdown"):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    requests.post(f"{BASE_URL}/sendMessage", json=payload, timeout=10)

def send_welcome(chat_id):
    text = (
        "🅿 *Benvenuto su ParkPulse\\!*\n\n"
        "Monitoro i parcheggi di Bologna, Torino e Firenze in tempo reale\\.\n\n"
        "*Comandi disponibili:*\n"
        "🅱 /bologna — Parcheggi Bologna\n"
        "🔺 /torino — Parcheggi Torino\n"
        "🌸 /firenze — Parcheggi Firenze\n"
        "🔔 /iscrivi — Aggiornamento ogni mattina alle 8:00\n"
        "🔕 /disiscrivi — Disattiva aggiornamenti\n"
        "☕ /sostieni — Aiuta ParkPulse a restare gratuito\n\n"
        "🌐 [parkpulse\\.it](https://parkpulse.it)"
    )
    send_message(chat_id, text, parse_mode="MarkdownV2")

# ─── Gestione comandi ───

def handle_update(update):
    msg = update.get("message", {})
    chat_id = msg.get("chat", {}).get("id")
    text    = msg.get("text", "").strip().lower()
    if not chat_id or not text:
        return

    subs = load_subscribers()

    if text.startswith("/start") or text.startswith("/help"):
        send_welcome(chat_id)

    elif text.startswith("/bologna"):
        send_message(chat_id, "⏳ Carico dati Bologna...")
        send_message(chat_id, format_snapshot("bologna"))

    elif text.startswith("/torino"):
        send_message(chat_id, "⏳ Carico dati Torino...")
        send_message(chat_id, format_snapshot("torino"))

    elif text.startswith("/firenze"):
        send_message(chat_id, "⏳ Carico dati Firenze...")
        send_message(chat_id, format_snapshot("firenze"))

    elif text.startswith("/iscrivi"):
        city = "bologna"
        for c in ["bologna", "torino", "firenze"]:
            if c in text:
                city = c
                break
        subs[str(chat_id)] = {"city": city, "active": True}
        save_subscribers(subs)
        send_message(chat_id,
            f"✅ Iscritto! Riceverai uno snapshot di *{city.title()}* ogni mattina alle 8:00.\n\n"
            f"Per cambiare città: /iscrivi bologna | /iscrivi torino | /iscrivi firenze\n"
            f"Per disattivare: /disiscrivi",
        )

    elif text.startswith("/disiscrivi"):
        if str(chat_id) in subs:
            subs[str(chat_id)]["active"] = False
            save_subscribers(subs)
        send_message(chat_id, "🔕 Aggiornamenti disattivati. Usa /iscrivi per riattivarli.")

    elif text.startswith("/sostieni") or text.startswith("/dona"):
        send_message(chat_id, MSG_SOSTEGNO)

    else:
        send_message(chat_id,
            "Non capisco 😅 Usa /bologna, /torino o /firenze per vedere i parcheggi.\n"
            "Digita /help per tutti i comandi."
        )

# ─── Broadcast mattutino (chiamato da GitHub Actions) ───

MSG_SOSTEGNO = (
    "☕ *ParkPulse è gratuito, indipendente e senza pubblicità.*\n"
    "Se ti fa risparmiare tempo, puoi aiutarci a coprire server e database: "
    "[offrici un caffè](https://paypal.me/parkpulse/3EUR) 🙏\n"
    "📊 Orari migliori e classifiche: [Osservatorio](https://parkpulse.it/osservatorio/)"
)

def broadcast_morning():
    """Invia snapshot mattutino a tutti gli iscritti attivi."""
    subs = load_subscribers()
    sent = 0
    cache = {}
    for key, info in subs.items():
        if not info.get("active"):
            continue
        city = info.get("city", "bologna")
        # Supporta sia formato {"chat_id": 123} che chiave numerica
        chat_id = info.get("chat_id") or int(key)
        if city not in cache:
            cache[city] = format_snapshot(city)
        testo = "☀️ *Buongiorno da ParkPulse!*\n\n" + cache[city]
        # Una volta a settimana (lunedì) un promemoria gentile per sostenere il progetto
        if datetime.now(ZoneInfo("Europe/Rome")).weekday() == 0:
            testo += "\n\n" + MSG_SOSTEGNO
        send_message(int(chat_id), testo)
        sent += 1
    print(f"Broadcast inviato a {sent} iscritti")

# ─── Polling (per sviluppo locale) ───

def run_polling():
    print("ParkPulse Bot avviato — polling...")
    offset = 0
    while True:
        try:
            r = requests.get(f"{BASE_URL}/getUpdates",
                             params={"offset": offset, "timeout": 30}, timeout=35)
            updates = r.json().get("result", [])
            for upd in updates:
                handle_update(upd)
                offset = upd["update_id"] + 1
        except Exception as e:
            print(f"Errore polling: {e}")
            import time; time.sleep(5)

if __name__ == "__main__":
    import sys
    import threading
    from http.server import HTTPServer, BaseHTTPRequestHandler

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ParkPulse Bot OK")
        def log_message(self, *args):
            pass  # Silenzia i log HTTP

    if len(sys.argv) > 1 and sys.argv[1] == "broadcast":
        broadcast_morning()
    else:
        # Avvia server HTTP su porta 10000 per Render
        port = int(os.environ.get("PORT", 10000))
        server = HTTPServer(("0.0.0.0", port), HealthHandler)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        print(f"Health server attivo su porta {port}")
        run_polling()
