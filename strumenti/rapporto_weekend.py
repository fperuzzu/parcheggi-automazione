"""
rapporto_weekend.py — numeri di un weekend a confronto con il solito (sola lettura)
──────────────────────────────────────────────────────────────────────────────────
Uso: TURSO_URL=... TURSO_TOKEN=... python strumenti/rapporto_weekend.py 2026-12-13 [uscita.json]
La data è il sabato. Per ogni città calcola, in ora italiana:
  - occupazione oraria (pesata sui posti) di sabato e domenica, ora di punta, ore sopra 80% e 90%
  - confronto con i sabati "normali" (stessa ora, sabati nei 120 giorni prima del 1° del mese)
    e con i feriali della settimana prima (mar–gio)
  - per parcheggio: punta del sabato, ora in cui supera il 95% (pieno), minuti pieno
  - numero di letture per giorno (qualità del dato)
Scrive un JSON (per la pagina dell'Osservatorio) e un riepilogo leggibile.
"""
import json
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from motore_db import TursoDB  # noqa: E402

ROMA, UTC = ZoneInfo("Europe/Rome"), ZoneInfo("UTC")
ORE = range(8, 22)
CITTA = ["Bologna", "Torino", "Firenze"]
db = TursoDB(os.environ["TURSO_URL"], os.environ["TURSO_TOKEN"])


def q(sql, params=None):
    res = db.execute(sql, params)["results"][0]["response"]["result"]
    return [[c.get("value") for c in r] for r in res["rows"]]


def righe_giorno(g):
    """Tutte le letture valide del giorno locale g: (citta, nome, liberi, totali, ora_locale)."""
    a = datetime(g.year, g.month, g.day, tzinfo=ROMA).astimezone(UTC)
    b = a + timedelta(days=1)
    out = []
    for c, n, lib, tot, ts in q("SELECT citta, nome, liberi, totali, timestamp FROM storico WHERE timestamp >= ? AND "
                                "timestamp < ? AND totali > 0 AND liberi IS NOT NULL",
                                [a.strftime("%Y-%m-%d %H:%M:%S"), b.strftime("%Y-%m-%d %H:%M:%S")]):
        lib, tot = int(lib), int(tot)
        if 0 <= lib <= tot:
            lt = datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).astimezone(ROMA)
            out.append((c, n, lib, tot, lt))
    return out


def profilo(righe):
    """{citta: {ora: occ pesata}}, {(citta,nome): {ora: occ}}, letture per città."""
    cella = defaultdict(list)
    letture = defaultdict(set)
    for c, n, lib, tot, lt in righe:
        cella[(c, n, lt.hour)].append((1 - lib / tot) * 100)
        letture[c].add(lt.strftime("%H:%M"))
    park = defaultdict(dict)
    posti = {}
    for (c, n, h), v in cella.items():
        park[(c, n)][h] = sum(v) / len(v)
    for c, n, lib, tot, lt in righe:
        posti[(c, n)] = tot
    citta = defaultdict(dict)
    for c in CITTA:
        for h in range(24):
            v = [(park[k][h], posti[k]) for k in park if k[0] == c and h in park[k]]
            if v:
                citta[c][h] = sum(o * t for o, t in v) / sum(t for _, t in v)
    return citta, park, posti, {c: len(s) for c, s in letture.items()}


def media_profili(giorni):
    acc = defaultdict(lambda: defaultdict(list))
    for g in giorni:
        cp, _, _, _ = profilo(righe_giorno(g))
        for c, ore in cp.items():
            for h, v in ore.items():
                acc[c][h].append(v)
    return {c: {h: sum(v) / len(v) for h, v in ore.items()} for c, ore in acc.items()}, \
           {c: max((len(v) for v in ore.values()), default=0) for c, ore in acc.items()}


def main():
    sab = date.fromisoformat(sys.argv[1])
    assert sab.weekday() == 5, "la data deve essere un sabato"
    dom = sab + timedelta(days=1)
    uscita = sys.argv[2] if len(sys.argv) > 2 else f"rapporto-{sab}.json"

    r_sab, r_dom = righe_giorno(sab), righe_giorno(dom)
    p_sab, park_sab, posti, let_sab = profilo(r_sab)
    p_dom, park_dom, _, let_dom = profilo(r_dom)
    # Sabati "normali": dal giorno 120 prima, fino al 1° del mese del weekend (esclusi i sabati di dicembre)
    limite = sab.replace(day=1)
    sabati = [limite - timedelta(days=d) for d in range(1, 121) if (limite - timedelta(days=d)).weekday() == 5]
    p_norm, n_sabati = media_profili(sabati)
    # Mercoledì e giovedì della stessa settimana (il martedì può essere festivo, es. 8 dicembre;
    # il venerdì prima delle feste è già "da shopping")
    feriali = [sab - timedelta(days=d) for d in (3, 2)]
    p_fer, _ = media_profili(feriali)

    rapporto = {"sabato": sab.isoformat(), "domenica": dom.isoformat(), "generato": datetime.now(UTC).isoformat()[:19],
                "citta": {}}
    for c in CITTA:
        ps, pd = p_sab.get(c, {}), p_dom.get(c, {})
        if not ps:
            continue
        ore_ps = {h: v for h, v in ps.items() if h in ORE}
        punta = max(ore_ps.items(), key=lambda x: x[1]) if ore_ps else None
        pk = []
        for (cc, n), ore in park_sab.items():
            if cc != c:
                continue
            ore_g = {h: v for h, v in ore.items() if h in ORE}
            if not ore_g:
                continue
            # "Pieno" solo se resta oltre il 95% per almeno 3 ore di fila (non un attimo di punta)
            pieno_da = next((h for h in sorted(ore_g)
                             if all(ore_g.get(h + k, 0) >= 95 for k in range(3))), None)
            mx = max(ore_g.items(), key=lambda x: x[1])
            norm = None  # media dello stesso parcheggio nei sabati normali, se c'è
            pk.append({"nome": n, "posti": posti[(cc, n)], "punta_ora": mx[0], "punta_occ": round(mx[1], 1),
                       "pieno_da": pieno_da,
                       "occ_15_19": round(sum(ore_g.get(h, 0) for h in range(15, 19)) / max(1, sum(1 for h in range(15, 19) if h in ore_g)), 1)})
        pk.sort(key=lambda x: -x["punta_occ"])
        rapporto["citta"][c] = {
            "letture": {"sabato": let_sab.get(c, 0), "domenica": let_dom.get(c, 0)},
            "parcheggi": len(pk),
            "posti": sum(x["posti"] for x in pk),
            "sabato": {h: round(v, 1) for h, v in sorted(ps.items())},
            "domenica": {h: round(v, 1) for h, v in sorted(pd.items())},
            "sabato_normale": {h: round(v, 1) for h, v in sorted(p_norm.get(c, {}).items())},
            "sabati_normali_usati": n_sabati.get(c, 0),
            "feriale": {h: round(v, 1) for h, v in sorted(p_fer.get(c, {}).items())},
            "punta": {"ora": punta[0], "occ": round(punta[1], 1)} if punta else None,
            "ore_sopra_80": [h for h in ORE if ps.get(h, 0) >= 80],
            "ore_sopra_90": [h for h in ORE if ps.get(h, 0) >= 90],
            "parcheggi_dettaglio": pk,
        }
    with open(uscita, "w", encoding="utf-8") as f:
        json.dump(rapporto, f, ensure_ascii=False, indent=1)

    righe = [f"## Weekend {sab:%d/%m} – {dom:%d/%m}"]
    for c, d in rapporto["citta"].items():
        righe.append(f"\n### {c} — {d['parcheggi']} parcheggi, {d['posti']} posti; letture sab {d['letture']['sabato']}, "
                     f"dom {d['letture']['domenica']}; sabati normali di confronto: {d['sabati_normali_usati']}")
        righe.append("| Ora | Sabato | Domenica | Sabato normale | Feriale |")
        righe.append("|---|---|---|---|---|")
        for h in ORE:
            f_ = lambda x: f"{x[h]:.0f}%" if h in x else "—"  # noqa: E731
            righe.append(f"| {h}:00 | {f_(d['sabato'])} | {f_(d['domenica'])} | {f_(d['sabato_normale'])} | {f_(d['feriale'])} |")
        righe.append(f"Punta sabato: {d['punta']}. Ore ≥80%: {d['ore_sopra_80']}. Ore ≥90%: {d['ore_sopra_90']}")
        righe.append("Più pieni: " + "; ".join(f"{x['nome']} {x['punta_occ']:.0f}% alle {x['punta_ora']}"
                                               + (f" (pieno dalle {x['pieno_da']})" if x['pieno_da'] is not None else "")
                                               for x in d["parcheggi_dettaglio"][:6]))
    testo = "\n".join(righe)
    print(testo)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(testo + "\n")


if __name__ == "__main__":
    main()
