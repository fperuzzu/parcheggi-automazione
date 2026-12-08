"""
pulizia_db.py — rimuove dallo storico i dati non reali
───────────────────────────────────────────────────────
1. Firenze: dal 01/09/2026 la fonte open data ripete sempre gli stessi valori.
   Per ogni parcheggio trova l'ultima lettura in cui il valore era diverso da quello
   "congelato" e cancella tutte le righe successive (copie del dato fermo).
2. Parcheggi salvati con capienza inventata (vecchio fallback dello scraper),
   oggi non più raccolti: vedi ELIMINA_PARCHEGGI.

Uso:
  python pulizia_db.py            # prova: mostra cosa verrebbe cancellato
  python pulizia_db.py --applica  # cancella davvero
"""
import argparse
import os

from motore_db import TursoDB

# Pulizia già eseguita il 02/12/2026 (Stazione Binario 16 salvato con capienza 600 inventata).
# Dal 12/2026 Firenze arriva dal nuovo open data con la capienza ufficiale (Binario 16: 41 posti): lista vuota.
ELIMINA_PARCHEGGI = []
MIN_RIGHE_FERME = 50   # sotto questa soglia una serie costante non è considerata "fonte ferma"


def righe(db, sql, params=None):
    res = db.execute(sql, params)["results"][0]["response"]["result"]
    return [[c.get("value") for c in r] for r in res["rows"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--applica", action="store_true")
    args = ap.parse_args()
    db = TursoDB(os.environ["TURSO_URL"], os.environ["TURSO_TOKEN"])

    totale = int(righe(db, "SELECT COUNT(*) FROM storico")[0][0])
    print(f"Righe totali nello storico: {totale}")
    cancellazioni = []

    for (nome,) in righe(db, "SELECT DISTINCT nome FROM storico WHERE citta = 'Firenze'"):
        if ("Firenze", nome) in ELIMINA_PARCHEGGI:
            continue
        ultimo_ts, ultimo_val = righe(db,
            "SELECT timestamp, liberi FROM storico WHERE citta='Firenze' AND nome=? "
            "ORDER BY timestamp DESC LIMIT 1", [nome])[0]
        diverso = righe(db,
            "SELECT MAX(timestamp) FROM storico WHERE citta='Firenze' AND nome=? AND CAST(liberi AS INTEGER) != CAST(? AS INTEGER)",
            [nome, ultimo_val])[0][0]
        if diverso:
            cond, params = "citta='Firenze' AND nome=? AND timestamp > ?", [nome, diverso]
        else:
            cond, params = "citta='Firenze' AND nome=?", [nome]
        n = int(righe(db, f"SELECT COUNT(*) FROM storico WHERE {cond}", params)[0][0])
        if n < MIN_RIGHE_FERME:
            print(f"  {nome}: solo {n} righe costanti in coda, non tocco nulla")
            continue
        print(f"  {nome}: valore fermo a {ultimo_val} liberi dopo {diverso or 'sempre'} "
              f"→ {n} righe da cancellare (ultima {ultimo_ts})")
        cancellazioni.append((cond, params, n))

    for citta, nome in ELIMINA_PARCHEGGI:
        n = int(righe(db, "SELECT COUNT(*) FROM storico WHERE citta=? AND nome=?", [citta, nome])[0][0])
        if n:
            print(f"  {citta} › {nome}: capienza inventata → {n} righe da cancellare")
            cancellazioni.append(("citta=? AND nome=?", [citta, nome], n))

    tot_canc = sum(c[2] for c in cancellazioni)
    print(f"Totale righe da cancellare: {tot_canc} su {totale}")
    if not args.applica:
        print("PROVA: nessuna riga cancellata (usa --applica)")
        return
    for cond, params, _ in cancellazioni:
        db.execute(f"DELETE FROM storico WHERE {cond}", params)
    for citta, nome in ELIMINA_PARCHEGGI:
        db.execute("DELETE FROM parcheggi_info WHERE citta=? AND nome=?", [citta, nome])
    dopo = int(righe(db, "SELECT COUNT(*) FROM storico")[0][0])
    print(f"Cancellate {totale - dopo} righe. Righe rimaste: {dopo}")


if __name__ == "__main__":
    main()
