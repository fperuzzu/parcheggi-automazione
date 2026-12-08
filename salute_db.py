"""
salute_db.py — controllo quotidiano della raccolta dati (sola lettura)
──────────────────────────────────────────────────────────────────────
Segnala un problema se, nelle ultime 24 ore:
  - una città ha meno di MIN_LETTURE letture (ideale: 96, una ogni 15 minuti);
  - l'ultimo dato di una città è più vecchio di MAX_RITARDO_ORE;
  - live.json (usato dal sito) è più vecchio di MAX_RITARDO_ORE.

In caso di problemi termina con errore: GitHub invia un'email al proprietario del repository.
Se sono impostati i secret TELEGRAM_BOT_TOKEN e TELEGRAM_ADMIN_CHAT_ID, manda anche un messaggio Telegram
(sempre in caso di problemi; con --sempre anche quando va tutto bene).
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

from motore_db import TursoDB

CITTA = ["Bologna", "Torino", "Firenze"]
MIN_LETTURE = 80
MAX_RITARDO_ORE = 2
LIVE_JSON = "https://raw.githubusercontent.com/fperuzzu/parcheggi-automazione/live-data/live.json"


def q(db, sql, params=None):
    res = db.execute(sql, params)["results"][0]["response"]["result"]
    return [[c.get("value") for c in r] for r in res["rows"]]


def telegram(testo):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_ADMIN_CHAT_ID")
    if not token or not chat:
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": testo, "disable_web_page_preview": True}, timeout=20)
        return r.ok
    except requests.RequestException:
        return False


def main():
    adesso = datetime.now(timezone.utc).replace(tzinfo=None)
    dal = (adesso - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    db = TursoDB(os.environ["TURSO_URL"], os.environ["TURSO_TOKEN"])
    righe, problemi = [], []

    for c in CITTA:
        n, ultimo, parcheggi = q(db, "SELECT COUNT(DISTINCT timestamp), MAX(timestamp), COUNT(DISTINCT nome) "
                                     "FROM storico WHERE citta=? AND timestamp >= ?", [c, dal])[0]
        n = int(n or 0)
        ritardo = (adesso - datetime.strptime(ultimo[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600 if ultimo else None
        stato = "ok"
        if n < MIN_LETTURE:
            stato = "POCHE LETTURE"
            problemi.append(f"{c}: {n} letture nelle ultime 24 ore (minimo {MIN_LETTURE})")
        if ritardo is None or ritardo > MAX_RITARDO_ORE:
            stato = "FERMA"
            problemi.append(f"{c}: ultimo dato " + (f"di {ritardo:.1f} ore fa" if ritardo is not None else "assente"))
        righe.append(f"{c}: {n} letture in 24 h, {parcheggi or 0} parcheggi, ultimo dato "
                     + (f"{ritardo:.1f} h fa" if ritardo is not None else "assente") + f" — {stato}")

    try:
        live = requests.get(LIVE_JSON, timeout=20).json()
        agg = datetime.strptime(live["aggiornato"][:19], "%Y-%m-%dT%H:%M:%S")
        rit = (adesso - agg).total_seconds() / 3600
        righe.append(f"Sito (live.json): aggiornato {rit:.1f} h fa")
        if rit > MAX_RITARDO_ORE:
            problemi.append(f"live.json del sito fermo da {rit:.1f} ore")
    except Exception as e:  # noqa: BLE001 — qualsiasi errore qui è un problema da segnalare
        problemi.append(f"live.json non leggibile ({e.__class__.__name__})")

    titolo = "⚠️ ParkPulse: problema nella raccolta dati" if problemi else "✅ ParkPulse: raccolta dati regolare"
    testo = "\n".join([titolo, ""] + [f"• {p}" for p in problemi] + ([""] if problemi else []) + righe)
    print(testo)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("## " + titolo + "\n\n" + "\n".join(f"- {r}" for r in problemi + righe) + "\n")
    if problemi or "--sempre" in sys.argv:
        print("Telegram:", "inviato" if telegram(testo) else "non configurato o non riuscito")
    sys.exit(1 if problemi else 0)


if __name__ == "__main__":
    main()
