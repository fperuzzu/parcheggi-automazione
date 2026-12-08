"""
backup_db.py — copia completa del database Turso in file CSV compressi (sola lettura)
──────────────────────────────────────────────────────────────────────────────────
Crea nella cartella indicata:
  storico.csv.gz         tutte le rilevazioni (id, citta, nome, liberi, totali, timestamp UTC)
  parcheggi_info.csv.gz  anagrafica (coordinate e capienza)
  LEGGIMI.txt            contenuto, numero di righe e come ripristinare

Uso: TURSO_URL=... TURSO_TOKEN=... python backup_db.py cartella_di_uscita
"""
import csv
import gzip
import os
import sys
from datetime import datetime, timezone

from motore_db import TursoDB

PAGINA = 5000


def q(db, sql, params=None):
    res = db.execute(sql, params)["results"][0]["response"]["result"]
    return [c["name"] for c in res["cols"]], [[c.get("value") for c in r] for r in res["rows"]]


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "backup"
    os.makedirs(out, exist_ok=True)
    db = TursoDB(os.environ["TURSO_URL"], os.environ["TURSO_TOKEN"])

    totale = int(q(db, "SELECT COUNT(*) FROM storico")[1][0][0])   # prima dell'export: intanto ne arrivano altre
    # Storico a pagine per id (le risposte HTTP di Turso hanno un limite di dimensione)
    n_storico, ultimo_id = 0, -1
    with gzip.open(os.path.join(out, "storico.csv.gz"), "wt", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "citta", "nome", "liberi", "totali", "timestamp"])
        while True:
            _, righe = q(db, "SELECT rowid AS id, citta, nome, liberi, totali, timestamp FROM storico "
                             "WHERE rowid > ? ORDER BY rowid LIMIT ?", [ultimo_id, PAGINA])
            if not righe:
                break
            w.writerows(righe)
            n_storico += len(righe)
            ultimo_id = int(righe[-1][0])

    cols, info = q(db, "SELECT * FROM parcheggi_info ORDER BY citta, nome")
    with gzip.open(os.path.join(out, "parcheggi_info.csv.gz"), "wt", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(info)

    quando = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with open(os.path.join(out, "LEGGIMI.txt"), "w", encoding="utf-8") as f:
        f.write(f"""Backup ParkPulse del {quando}
storico.csv.gz: {n_storico} righe (nel database all'inizio del backup: {totale})
parcheggi_info.csv.gz: {len(info)} righe

Ripristino in SQLite:
  gunzip -k storico.csv.gz parcheggi_info.csv.gz
  sqlite3 parkpulse.db ".import --csv storico.csv storico" ".import --csv parcheggi_info.csv parcheggi_info"
""")
    print(f"Backup completato: {n_storico} righe di storico, {len(info)} parcheggi")
    if n_storico < totale:
        print(f"ATTENZIONE: esportate {n_storico} righe su {totale}")
        sys.exit(1)


if __name__ == "__main__":
    main()
