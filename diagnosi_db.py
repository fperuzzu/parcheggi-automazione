"""
diagnosi_db.py — controllo dello storico su Turso, in sola lettura
─────────────────────────────────────────────────────────────────
Non modifica nulla. Stampa (e scrive nel riepilogo di GitHub Actions):
  - righe, primo e ultimo dato per città
  - letture per giorno (ultimi 14 giorni) e buchi più lunghi
  - righe duplicate, valori impossibili, parcheggi senza anagrafica
  - serie "ferme" (stesso valore ripetuto a lungo), segno di una fonte bloccata
  - indici presenti

Uso: TURSO_URL=... TURSO_TOKEN=... python diagnosi_db.py
"""
import os
from datetime import datetime, timedelta, timezone

from motore_db import TursoDB

db = TursoDB(os.environ["TURSO_URL"], os.environ["TURSO_TOKEN"])
out = []


def q(sql, params=None):
    res = db.execute(sql, params)["results"][0]["response"]["result"]
    return [[c.get("value") for c in r] for r in res["rows"]]


def p(riga=""):
    print(riga)
    out.append(riga)


def ts(s):
    return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")


p("## Diagnosi database ParkPulse")
p(f"Eseguita: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC")
p()
p("### Righe per città")
p("| Città | Righe | Parcheggi | Primo dato | Ultimo dato | Letture distinte |")
p("|---|---|---|---|---|---|")
citta = []
for c, n, np, a, b, nl in q("SELECT citta, COUNT(*), COUNT(DISTINCT nome), MIN(timestamp), MAX(timestamp), "
                            "COUNT(DISTINCT timestamp) FROM storico GROUP BY citta ORDER BY citta"):
    citta.append(c)
    p(f"| {c} | {n} | {np} | {a} | {b} | {nl} |")

p()
p("### Letture (orari distinti) per giorno, ultimi 14 giorni — ideale: 96 al giorno (ogni 15 min)")
dal = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
per_giorno = {}
for c, g, n in q("SELECT citta, substr(timestamp,1,10), COUNT(DISTINCT timestamp) FROM storico "
                 "WHERE timestamp >= ? GROUP BY citta, substr(timestamp,1,10)", [dal]):
    per_giorno.setdefault(g, {})[c] = n
p("| Giorno | " + " | ".join(citta) + " |")
p("|---|" + "---|" * len(citta))
for g in sorted(per_giorno):
    p(f"| {g} | " + " | ".join(str(per_giorno[g].get(c, 0)) for c in citta) + " |")

p()
p("### Buchi più lunghi negli ultimi 14 giorni")
for c in citta:
    tt = [ts(r[0]) for r in q("SELECT DISTINCT timestamp FROM storico WHERE citta=? AND timestamp >= ? "
                              "ORDER BY timestamp", [c, dal])]
    buchi = sorted(((b - a, a, b) for a, b in zip(tt, tt[1:])), reverse=True)[:3]
    if not tt:
        p(f"- {c}: nessuna lettura")
        continue
    media = (tt[-1] - tt[0]) / max(1, len(tt) - 1)
    p(f"- {c}: intervallo medio tra letture {media.total_seconds() / 3600:.1f} h; buchi più lunghi: " +
      ", ".join(f"{d.total_seconds() / 3600:.0f} h ({a:%d/%m %H:%M} → {b:%d/%m %H:%M})" for d, a, b in buchi))

p()
p("### Qualità dei valori")
dup = q("SELECT COUNT(*) FROM (SELECT citta, nome, timestamp, COUNT(*) n FROM storico "
        "GROUP BY citta, nome, timestamp HAVING n > 1)")[0][0]
p(f"- Righe duplicate (stessa città, parcheggio e ora): {dup} gruppi")
for etichetta, cond in [
    ("liberi negativi", "CAST(liberi AS INTEGER) < 0"),
    ("liberi > capienza", "CAST(liberi AS INTEGER) > CAST(totali AS INTEGER)"),
    ("capienza mancante o zero", "totali IS NULL OR CAST(totali AS INTEGER) <= 0"),
    ("liberi mancanti", "liberi IS NULL"),
]:
    righe = q(f"SELECT citta, nome, COUNT(*) FROM storico WHERE {cond} GROUP BY citta, nome ORDER BY 3 DESC")
    tot = sum(int(r[2]) for r in righe)
    p(f"- {etichetta}: {tot} righe" + (" — " + ", ".join(f"{r[0]}/{r[1]} ({r[2]})" for r in righe[:6]) if righe else ""))
cap = q("SELECT citta, nome, COUNT(DISTINCT totali), MIN(CAST(totali AS INTEGER)), MAX(CAST(totali AS INTEGER)) "
        "FROM storico GROUP BY citta, nome HAVING COUNT(DISTINCT totali) > 1 ORDER BY 3 DESC")
p(f"- Parcheggi con capienza che cambia nel tempo: {len(cap)}" +
  (" — " + ", ".join(f"{r[0]}/{r[1]} ({r[3]}–{r[4]})" for r in cap[:6]) if cap else ""))

p()
p("### Serie ferme (ultime 30 letture tutte uguali) — possibile fonte bloccata")
ferme = []
for c, nome in q("SELECT DISTINCT citta, nome FROM storico"):
    v = q("SELECT liberi FROM storico WHERE citta=? AND nome=? ORDER BY timestamp DESC LIMIT 30", [c, nome])
    if len(v) == 30 and len({r[0] for r in v}) == 1:
        ferme.append(f"{c}/{nome} (fermo a {v[0][0]})")
p("- " + (", ".join(ferme) if ferme else "nessuna"))

p()
p("### Anagrafica")
senza = q("SELECT DISTINCT s.citta, s.nome FROM storico s LEFT JOIN parcheggi_info i "
          "ON i.citta = s.citta AND i.nome = s.nome WHERE i.nome IS NULL")
p(f"- Parcheggi nello storico senza anagrafica (coordinate): {len(senza)}" +
  (" — " + ", ".join(f"{r[0]}/{r[1]}" for r in senza[:10]) if senza else ""))
orfani = q("SELECT i.citta, i.nome FROM parcheggi_info i LEFT JOIN (SELECT DISTINCT citta, nome FROM storico) s "
           "ON i.citta = s.citta AND i.nome = s.nome WHERE s.nome IS NULL")
p(f"- Parcheggi in anagrafica mai presenti nello storico: {len(orfani)}" +
  (" — " + ", ".join(f"{r[0]}/{r[1]}" for r in orfani[:10]) if orfani else ""))

p()
p("### Indici")
for nome, tab, sql in q("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index'"):
    p(f"- {tab}.{nome}: {sql or '(automatico)'}")

if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")

# Riepilogo mensile anche su Telegram (se configurato)
_tok, _chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_ADMIN_CHAT_ID")
if _tok and _chat:
    import requests
    testo = "\n".join(r for r in out if not r.startswith("|---"))[:3900]
    try:
        requests.post(f"https://api.telegram.org/bot{_tok}/sendMessage",
                      json={"chat_id": _chat, "text": "📊 Diagnosi mensile ParkPulse\n\n" + testo}, timeout=20)
    except requests.RequestException:
        pass
