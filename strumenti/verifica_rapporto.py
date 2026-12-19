"""
verifica_rapporto.py — controllo indipendente dei numeri di un rapporto weekend (sola lettura)
──────────────────────────────────────────────────────────────────────────────────────────────
Ricalcola con SQL puro (senza il codice di rapporto_weekend.py) e mostra le letture grezze:
  1. occupazione 15–19 del sabato per città = SUM(occupati)/SUM(posti) su tutte le letture
  2. per ogni parcheggio dato "pieno": letture grezze del sabato (ora, liberi, totali), quante volte
     liberi=0, e se lo stesso valore resta identico a lungo (possibile sensore fermo)
  3. lo stesso parcheggio nei feriali: riempimento credibile anche in altri giorni?
  4. quante letture ha ogni sabato usato come "sabato normale"
Uso: python strumenti/verifica_rapporto.py 2026-12-12
"""
import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from motore_db import TursoDB  # noqa: E402

ROMA, UTC = ZoneInfo("Europe/Rome"), ZoneInfo("UTC")
db = TursoDB(os.environ["TURSO_URL"], os.environ["TURSO_TOKEN"])
PIENI = {"Bologna": ["VIII Agosto"],
         "Torino": ["RE UMBERTO", "BODONI", "VALDO FUSI", "VITTORIO", "ROMA S.CARLO CASTELLO", "SANTO STEFANO", "CERNAIA"],
         "Firenze": ["Beccaria", "Sant’Ambrogio", "Stazione Binario 16", "Oltrarno – Calza"]}


def q(sql, params=None):
    res = db.execute(sql, params)["results"][0]["response"]["result"]
    return [[c.get("value") for c in r] for r in res["rows"]]


def utc(g, h):
    return datetime(g.year, g.month, g.day, h, tzinfo=ROMA).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


sab = date.fromisoformat(sys.argv[1])
dom = sab + timedelta(days=1)
print(f"# Verifica rapporto {sab} – {dom}\n")

print("## 1. Occupazione 15–19 (SUM occupati / SUM posti, tutte le letture)")
for g in (sab, dom):
    for c, occ, n, np in q("SELECT citta, 100.0*SUM(totali-liberi)/SUM(totali), COUNT(*), COUNT(DISTINCT nome) FROM storico "
                           "WHERE timestamp >= ? AND timestamp < ? AND totali > 0 AND liberi BETWEEN 0 AND totali "
                           "GROUP BY citta", [utc(g, 15), utc(g, 19)]):
        print(f"- {g} {c}: {float(occ):.1f}% ({n} righe, {np} parcheggi)")

print("\n## 2. Parcheggi dati 'pieni': letture grezze del sabato (ora italiana)")
for c, nomi in PIENI.items():
    for n in nomi:
        rows = q("SELECT timestamp, liberi, totali FROM storico WHERE citta=? AND nome=? AND timestamp >= ? AND timestamp < ? "
                 "ORDER BY timestamp", [c, n, utc(sab, 8), utc(sab, 22)])
        if not rows:
            print(f"- {c}/{n}: NESSUNA LETTURA")
            continue
        serie = [(datetime.strptime(t[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).astimezone(ROMA), int(l), int(tt))
                 for t, l, tt in rows]
        zeri = sum(1 for _, l, _ in serie if l == 0)
        distinti = len({l for _, l, _ in serie})
        # sequenza più lunga di valori identici consecutivi
        lung, best, prev = 0, 0, None
        for _, l, _ in serie:
            lung = lung + 1 if l == prev else 1
            best, prev = max(best, lung), l
        campione = " ".join(f"{d:%H:%M}={l}" for d, l, _ in serie if d.minute < 15 and 9 <= d.hour <= 20)
        print(f"- {c}/{n} (posti {serie[0][2]}): {len(serie)} letture, liberi=0 in {zeri}, valori diversi {distinti}, "
              f"max ripetizioni consecutive {best}\n    {campione}")

print("\n## 3. Stessi parcheggi nei feriali 8–11 dic: minimo di posti liberi e letture con liberi=0")
for c, nomi in PIENI.items():
    for n in nomi:
        r = q("SELECT MIN(liberi), SUM(CASE WHEN liberi=0 THEN 1 ELSE 0 END), COUNT(*), COUNT(DISTINCT liberi) FROM storico "
              "WHERE citta=? AND nome=? AND timestamp >= ? AND timestamp < ?", [c, n, utc(date(2026, 12, 8), 0), utc(date(2026, 12, 12), 0)])[0]
        print(f"- {c}/{n}: min liberi {r[0]}, liberi=0 in {r[1]} letture su {r[2]}, valori diversi {r[3]}")

print("\n## 3b. Parcheggi dati 'con più posto': il dato varia davvero? (feriali 9–11 dic e sabato)")
for c, n in [("Torino", "CAIO MARIO"), ("Torino", "PALAZZO NUOTO"), ("Torino", "MOLINETTE"), ("Bologna", "Autostazione"),
             ("Firenze", "Pieraccini Meyer"), ("Firenze", "Careggi CTO"), ("Firenze", "Alberti")]:
    r = q("SELECT MIN(liberi), MAX(liberi), MAX(totali), COUNT(DISTINCT liberi), COUNT(*) FROM storico "
          "WHERE citta=? AND nome=? AND timestamp >= ? AND timestamp < ?", [c, n, utc(date(2026, 12, 9), 0), utc(sab + timedelta(days=1), 0)])[0]
    print(f"- {c}/{n}: liberi da {r[0]} a {r[1]} su {r[2]} posti, {r[3]} valori diversi in {r[4]} letture")

print("\n## 4. Letture per sabato usato come 'sabato normale'")
limite = sab.replace(day=1)
for d in range(1, 121):
    g = limite - timedelta(days=d)
    if g.weekday() == 5:
        rr = q("SELECT citta, COUNT(DISTINCT timestamp) FROM storico WHERE timestamp >= ? AND timestamp < ? GROUP BY citta",
               [utc(g, 0), utc(g + timedelta(days=1), 0)])
        if rr:
            print(f"- {g}: " + ", ".join(f"{c} {n}" for c, n in rr))
