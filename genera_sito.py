"""
genera_sito.py — Pagine SEO, Osservatorio e Open Data dallo storico ParkPulse
────────────────────────────────────────────────────────────────────────────
Legge lo storico (Turso o SQLite locale), calcola per ogni parcheggio
l'occupazione media per giorno della settimana e ora (ora italiana) e genera:

  parcheggi/parcheggio-<nome>-<citta>.html   una pagina per parcheggio, con dati REALI
  osservatorio/index.html                    classifiche e indici per città (pagina da citare)
  data/parkpulse-stats.json                  open data aggregati (CC BY 4.0)
  data/parkpulse-orari.csv                   occupazione media giorno × ora
  sitemap.xml                                tutte le pagine
  index.html, <città>/index.html             aggiorna numeri e blocchi automatici

Uso:
  python genera_sito.py                       # Turso (TURSO_URL / TURSO_TOKEN)
  python genera_sito.py --sqlite file.db      # SQLite locale (test)
  python genera_sito.py --out /tmp/prova      # scrive altrove (test)

Nota sui timestamp: lo scraper salva in UTC; qui vengono convertiti in ora
italiana (CET/CEST) direttamente in SQL.
"""

import argparse
import csv
import html
import json
import os
import re
import sqlite3
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone

SITE = "https://parkpulse.it"
DASHBOARD = "https://parcheggi-automazione.streamlit.app"
DONAZIONE = "https://paypal.me/parkpulse"
TELEGRAM = "https://t.me/parkpulse_it_bot"
EMAIL = "info@parkpulse.it"

GIORNI_FINESTRA = 120      # giorni di storico usati per le statistiche
MIN_RILEVAZIONI = 150      # sotto questa soglia non pubblichiamo la pagina
MIN_GIORNI = 3
ATTIVO_ENTRO_GIORNI = 7    # parcheggi senza dati recenti sono considerati dismessi
ORE_GRIGLIA = list(range(6, 24))
ORE_GIORNO = range(8, 21)  # fascia 8:00–20:59 usata per medie e confronti

GIORNI = ["Domenica", "Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato"]
GIORNI_BREVI = ["Dom", "Lun", "Mar", "Mer", "Gio", "Ven", "Sab"]
ORDINE_SETTIMANA = [1, 2, 3, 4, 5, 6, 0]
FERIALI = [1, 2, 3, 4, 5]

CITTA = {
    "Bologna": {"slug": "bologna", "fonte": "Comune di Bologna — Open Data",
                "fonte_url": "https://opendata.comune.bologna.it"},
    "Torino": {"slug": "torino", "fonte": "5T Torino — Open Data",
               "fonte_url": "https://opendata.5t.torino.it"},
    "Firenze": {"slug": "firenze", "fonte": "Comune di Firenze — Open Data",
                "fonte_url": "https://opendata.comune.fi.it"},
}


# ─────────────────────────────────────────────
# SORGENTI DATI
# ─────────────────────────────────────────────
class SQLiteSource:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row

    def query(self, sql, params=()):
        return [dict(r) for r in self.conn.execute(sql, params)]


class TursoSource:
    def __init__(self, url, token):
        import requests
        self.requests = requests
        self.base = url.replace("libsql://", "https://")
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    @staticmethod
    def _val(v):
        t, x = v.get("type"), v.get("value")
        if t == "null" or x is None:
            return None
        if t == "integer":
            return int(x)
        if t == "float":
            return float(x)
        return x

    def query(self, sql, params=()):
        stmt = {"sql": sql}
        if params:
            stmt["args"] = [
                {"type": "integer", "value": str(p)} if isinstance(p, int)
                else {"type": "text", "value": str(p)}
                for p in params
            ]
        r = self.requests.post(
            f"{self.base}/v2/pipeline",
            json={"requests": [{"type": "execute", "stmt": stmt}, {"type": "close"}]},
            headers=self.headers, timeout=120,
        )
        r.raise_for_status()
        res = r.json()["results"][0]
        if res.get("type") == "error":
            raise RuntimeError(res.get("error"))
        data = res["response"]["result"]
        cols = [c["name"] for c in data["cols"]]
        return [dict(zip(cols, (self._val(v) for v in row))) for row in data["rows"]]


# ─────────────────────────────────────────────
# FUSO ORARIO — UTC → ora italiana in SQL
# ─────────────────────────────────────────────
def _ultima_domenica(anno, mese):
    d = date(anno, mese, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def espressione_ora_locale(anni):
    """Espressione SQL che converte `timestamp` (UTC) in ora italiana."""
    casi = []
    for a in sorted(anni):
        inizio = f"{_ultima_domenica(a, 3)} 01:00:00"
        fine = f"{_ultima_domenica(a, 10)} 01:00:00"
        casi.append(f"(timestamp >= '{inizio}' AND timestamp < '{fine}')")
    cond = " OR ".join(casi) or "0"
    return f"datetime(timestamp, CASE WHEN {cond} THEN '+2 hours' ELSE '+1 hours' END)"


# ─────────────────────────────────────────────
# UTILITY
# ─────────────────────────────────────────────
SIGLE = {"FS", "CTO", "SMN", "VIII", "II", "III", "IV", "XX", "XXV"}


def nome_leggibile(nome):
    if not nome.isupper():
        return nome
    parole = []
    for p in nome.split(" "):
        if p in SIGLE:
            parole.append(p)
        elif "'" in p:
            a, b = p.split("'", 1)
            parole.append(a.capitalize() + "'" + b.capitalize())
        else:
            # "S.CARLO" → "S.Carlo"
            parole.append(".".join(x.capitalize() for x in p.split(".")))
    return " ".join(parole)


def slugify(testo):
    t = unicodedata.normalize("NFKD", testo).encode("ascii", "ignore").decode()
    t = re.sub(r"[^a-zA-Z0-9]+", "-", t).strip("-").lower()
    return re.sub(r"-+", "-", t)


def slug_parcheggio(citta, nome):
    s = slugify(nome)
    if not s.startswith("parcheggio"):
        s = "parcheggio-" + s
    return f"{s}-{CITTA[citta]['slug']}"


def e(x):
    return html.escape(str(x), quote=True)


def num(n):
    return f"{int(n):,}".replace(",", ".")


def giorno_art(d):
    """0 → 'la domenica', 1 → 'il lunedì'"""
    return ("la " if d == 0 else "il ") + GIORNI[d].lower()


def ora(h):
    return f"{h:02d}:00"


def livello(occ):
    if occ is None:
        return "nd", "n.d."
    if occ < 60:
        return "facile", "Facile"
    if occ < 85:
        return "medio", "Medio"
    return "difficile", "Difficile"


def colore_cella(occ):
    """Scala verde → giallo → rosso coerente con la dashboard."""
    if occ is None:
        return "transparent"
    stops = [(0, (10, 158, 110)), (60, (240, 190, 40)), (85, (240, 120, 30)), (100, (210, 50, 50))]
    for (a, ca), (b, cb) in zip(stops, stops[1:]):
        if occ <= b:
            t = (occ - a) / (b - a) if b > a else 0
            c = [round(ca[i] + (cb[i] - ca[i]) * max(0, min(1, t))) for i in range(3)]
            return f"rgb({c[0]},{c[1]},{c[2]})"
    return "rgb(210,50,50)"


# ─────────────────────────────────────────────
# CARICAMENTO E CALCOLO
# ─────────────────────────────────────────────
def carica(src, oggi_utc):
    inizio = (oggi_utc - timedelta(days=GIORNI_FINESTRA)).strftime("%Y-%m-%d %H:%M:%S")
    anni = {oggi_utc.year - 1, oggi_utc.year}
    loc = espressione_ora_locale(anni)

    griglia = src.query(f"""
        SELECT citta, nome,
               CAST(strftime('%w', lt) AS INTEGER) AS dow,
               CAST(strftime('%H', lt) AS INTEGER) AS h,
               AVG(1.0 - 1.0 * liberi / totali) AS occ,
               SUM(CASE WHEN 1.0 * liberi / totali <= 0.05 THEN 1 ELSE 0 END) AS pieni,
               COUNT(*) AS n
        FROM (SELECT citta, nome, liberi, totali, {loc} AS lt
              FROM storico
              WHERE totali > 0 AND liberi IS NOT NULL AND liberi <= totali AND timestamp >= ?)
        GROUP BY citta, nome, dow, h
    """, (inizio,))

    sintesi = src.query("""
        SELECT citta, nome, COUNT(*) AS n, MIN(timestamp) AS primo, MAX(timestamp) AS ultimo,
               MAX(totali) AS totali, COUNT(DISTINCT substr(timestamp, 1, 10)) AS giorni
        FROM storico
        WHERE totali > 0 AND timestamp >= ?
        GROUP BY citta, nome
    """, (inizio,))

    tot = src.query("SELECT COUNT(*) AS n, MIN(timestamp) AS primo FROM storico")[0]

    try:
        info = src.query("SELECT citta, nome, lat, lon, totali FROM parcheggi_info")
    except Exception:
        info = []

    return griglia, sintesi, tot, info


def media_pesata(celle):
    n = sum(c["n"] for c in celle)
    if not n:
        return None
    return sum(c["occ"] * c["n"] for c in celle) / n


def calcola(griglia, sintesi, info, oggi_utc):
    limite_attivo = (oggi_utc - timedelta(days=ATTIVO_ENTRO_GIORNI)).strftime("%Y-%m-%d")
    info_map = {(r["citta"], r["nome"]): r for r in info}
    celle = {}
    for r in griglia:
        celle.setdefault((r["citta"], r["nome"]), []).append(
            {"dow": int(r["dow"]), "h": int(r["h"]), "occ": float(r["occ"]) * 100,
             "pieni": int(r["pieni"]), "n": int(r["n"])})

    parcheggi = []
    for s in sintesi:
        chiave = (s["citta"], s["nome"])
        if s["citta"] not in CITTA or chiave not in celle:
            continue
        if int(s["n"]) < MIN_RILEVAZIONI or int(s["giorni"]) < MIN_GIORNI:
            continue
        if str(s["ultimo"])[:10] < limite_attivo:
            continue
        cc = celle[chiave]
        grid = {(c["dow"], c["h"]): c for c in cc}

        def media(dows, ore=ORE_GIORNO):
            return media_pesata([grid[(d, h)] for d in dows for h in ore if (d, h) in grid])

        def picco_e_minimo(dows):
            per_ora = []
            for h in ORE_GIORNO:
                m = media_pesata([grid[(d, h)] for d in dows if (d, h) in grid])
                if m is not None:
                    per_ora.append((h, m))
            if not per_ora:
                return None, None
            return max(per_ora, key=lambda x: x[1]), min(per_ora, key=lambda x: x[1])

        profili = {}
        for chiave_p, dows in (("feriali", FERIALI), ("sabato", [6]), ("domenica", [0])):
            pk, mn = picco_e_minimo(dows)
            profili[chiave_p] = {"media": media(dows), "picco": pk, "minimo": mn}

        # Giorno più critico (media 8–20)
        per_giorno = [(d, media([d])) for d in range(7)]
        per_giorno = [x for x in per_giorno if x[1] is not None]
        giorno_critico = max(per_giorno, key=lambda x: x[1]) if per_giorno else None

        n_tot = sum(c["n"] for c in cc)
        pieni_tot = sum(c["pieni"] for c in cc)
        inf = info_map.get(chiave, {})

        # Orari consigliati nei feriali: ore 7–21 con occupazione < 70%
        consigliati = []
        for h in range(7, 22):
            m = media_pesata([grid[(d, h)] for d in FERIALI if (d, h) in grid])
            if m is not None and m < 70:
                consigliati.append(h)

        parcheggi.append({
            "citta": s["citta"],
            "nome": s["nome"],
            "nome_leggibile": nome_leggibile(s["nome"]),
            "slug": slug_parcheggio(s["citta"], s["nome"]),
            "totali": int(inf.get("totali") or s["totali"]),
            "lat": inf.get("lat"), "lon": inf.get("lon"),
            "rilevazioni": int(s["n"]),
            "giorni": int(s["giorni"]),
            "dal": str(s["primo"])[:10],
            "ultimo": str(s["ultimo"]),
            "grid": grid,
            "media_feriale": profili["feriali"]["media"],
            "media_settimana": media(range(7)),
            "profili": profili,
            "giorno_critico": giorno_critico,
            "pct_pieno": pieni_tot / n_tot * 100 if n_tot else 0,
            "consigliati": consigliati,
        })

    parcheggi.sort(key=lambda p: (p["citta"], -(p["media_feriale"] or 0)))
    return parcheggi


def fasce(ore):
    """[7,8,9,13,14] → '7:00–10:00, 13:00–15:00'"""
    if not ore:
        return ""
    gruppi, start, prev = [], ore[0], ore[0]
    for h in ore[1:]:
        if h != prev + 1:
            gruppi.append((start, prev))
            start = h
        prev = h
    gruppi.append((start, prev))
    return ", ".join(f"{a}:00–{b + 1}:00" for a, b in gruppi)


def frasi_parcheggio(p):
    nome = p["nome_leggibile"]
    out = []
    f = p["profili"]["feriali"]
    if f["picco"]:
        out.append(
            f"Nei giorni feriali il parcheggio {nome} è più pieno verso le <strong>{ora(f['picco'][0])}</strong> "
            f"(occupazione media {f['picco'][1]:.0f}%), mentre tra le 8 e le 21 il momento più tranquillo "
            f"è verso le <strong>{ora(f['minimo'][0])}</strong> ({f['minimo'][1]:.0f}%).")
    sa = p["profili"]["sabato"]
    if sa["picco"]:
        out.append(f"Il sabato il picco è alle <strong>{ora(sa['picco'][0])}</strong> "
                   f"({sa['picco'][1]:.0f}%); la domenica l'occupazione media in giornata è "
                   f"{(p['profili']['domenica']['media'] or 0):.0f}%.")
    if p["giorno_critico"]:
        out.append(f"Il giorno più difficile è <strong>{giorno_art(p['giorno_critico'][0])}</strong> "
                   f"(media {p['giorno_critico'][1]:.0f}% tra le 8 e le 21).")
    if p["pct_pieno"] >= 1:
        out.append(f"Negli ultimi {p['giorni']} giorni è risultato pieno o quasi (≤5% posti liberi) "
                   f"nel <strong>{p['pct_pieno']:.0f}%</strong> delle rilevazioni.")
    else:
        out.append(f"Negli ultimi {p['giorni']} giorni non è praticamente mai risultato pieno.")
    if p["consigliati"]:
        out.append(f"Nei feriali trovi posto più facilmente nelle fasce <strong>{fasce(p['consigliati'])}</strong>.")
    else:
        out.append("Nei feriali è spesso molto occupato in tutta la giornata: conviene "
                   "controllare la disponibilità in tempo reale prima di partire.")
    return out


# ─────────────────────────────────────────────
# TEMPLATE HTML
# ─────────────────────────────────────────────
CSS = """
:root{--orange:#d26f00;--orange-bg:rgba(224,120,0,.08);--orange-border:rgba(224,120,0,.25);
--bg:#fff;--bg2:#f7f7f9;--bg3:#efeff3;--border:#e4e4ec;--text:#111118;--sub:#55556a;--muted:#8a8a9c;
--green:#0a8f63;--red:#c0392b;--yellow:#b7791f;--radius:12px}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--orange:#ff9a1f;--orange-bg:rgba(255,140,0,.1);
--orange-border:rgba(255,140,0,.3);--bg:#09090f;--bg2:#10101c;--bg3:#17172a;--border:#25253c;--text:#f2f2f7;
--sub:#b8b8cf;--muted:#8585a8;--green:#1fd396;--red:#ff6b5b;--yellow:#f5b544}}
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:Inter,system-ui,-apple-system,Segoe UI,sans-serif;line-height:1.6;-webkit-font-smoothing:antialiased}
a{color:var(--orange)}
nav{position:sticky;top:0;z-index:50;display:flex;align-items:center;justify-content:space-between;gap:.5rem;
padding:0 1rem;height:56px;background:color-mix(in srgb,var(--bg) 92%,transparent);backdrop-filter:blur(12px);border-bottom:1px solid var(--border)}
.logo{font-family:'DM Mono',monospace;font-weight:500;color:var(--orange);text-decoration:none;white-space:nowrap}
.nav-links{display:flex;align-items:center;gap:.15rem;overflow-x:auto}
.nav-links a{color:var(--sub);text-decoration:none;font-size:.82rem;padding:6px 9px;border-radius:6px;white-space:nowrap}
.nav-links a:hover{color:var(--text)}
.nav-links a.btn{background:var(--orange);color:#fff;font-weight:700}
@media (max-width:560px){.nav-links a.hide-sm{display:none}}
main{max-width:920px;margin:0 auto;padding:1.25rem 1rem 3rem}
.crumbs{font-size:.78rem;color:var(--muted);margin-bottom:1rem}
.crumbs a{color:var(--muted);text-decoration:none}
.tag{display:inline-block;font-family:'DM Mono',monospace;font-size:.7rem;letter-spacing:.1em;text-transform:uppercase;
color:var(--orange);background:var(--orange-bg);border:1px solid var(--orange-border);padding:3px 10px;border-radius:99px;margin-bottom:.75rem}
h1{font-size:clamp(1.55rem,4.5vw,2.3rem);line-height:1.2;letter-spacing:-.02em;margin-bottom:.6rem}
h2{font-size:1.25rem;letter-spacing:-.01em;margin:2.2rem 0 .8rem}
h3{font-size:1rem;margin:1.2rem 0 .4rem}
.lead{color:var(--sub);font-size:1rem;max-width:680px}
.meta{font-size:.78rem;color:var(--muted);margin-top:.5rem}
.cta-row{display:flex;flex-wrap:wrap;gap:.6rem;margin:1.2rem 0 .4rem}
.cta{display:inline-block;background:var(--orange);color:#fff;font-weight:700;text-decoration:none;padding:11px 20px;border-radius:9px;font-size:.92rem}
.cta.sec{background:transparent;color:var(--text);border:1px solid var(--border)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.6rem;margin-top:1.4rem}
.kpi{background:var(--bg2);border:1px solid var(--border);border-radius:var(--radius);padding:.9rem 1rem}
.kpi .v{font-family:'DM Mono',monospace;font-size:1.45rem;font-weight:500;line-height:1.2}
.kpi .l{font-size:.75rem;color:var(--muted);margin-top:.2rem}
.facile{color:var(--green)}.medio{color:var(--yellow)}.difficile{color:var(--red)}
.box{background:var(--bg2);border:1px solid var(--border);border-radius:var(--radius);padding:1rem 1.2rem}
.box p+p{margin-top:.55rem}
.heat-wrap{overflow-x:auto;border:1px solid var(--border);border-radius:var(--radius);background:var(--bg2)}
table.heat{border-collapse:separate;border-spacing:2px;font-family:'DM Mono',monospace;font-size:.68rem;padding:.5rem;min-width:640px;width:100%}
table.heat th{color:var(--muted);font-weight:500;padding:2px}
table.heat th.d{text-align:left;padding-right:6px;color:var(--sub)}
table.heat td{text-align:center;color:#fff;border-radius:4px;height:30px;min-width:28px;text-shadow:0 1px 1px rgba(0,0,0,.35)}
table.heat td.nd{background:var(--bg3);color:var(--muted);text-shadow:none}
.legend{display:flex;align-items:center;gap:.5rem;font-size:.72rem;color:var(--muted);margin-top:.5rem;flex-wrap:wrap}
.legend .bar{width:140px;height:8px;border-radius:4px;background:linear-gradient(90deg,rgb(10,158,110),rgb(240,190,40) 60%,rgb(240,120,30) 85%,rgb(210,50,50))}
table.rank{width:100%;border-collapse:collapse;font-size:.85rem}
table.rank th{text-align:left;font-size:.7rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:600;padding:.5rem .4rem;border-bottom:1px solid var(--border)}
table.rank td{padding:.55rem .4rem;border-bottom:1px solid var(--border);vertical-align:top}
table.rank td.n{font-family:'DM Mono',monospace;white-space:nowrap}
.rank-wrap{overflow-x:auto}
.pill{display:inline-block;font-family:'DM Mono',monospace;font-size:.72rem;padding:1px 8px;border-radius:99px;border:1px solid currentColor}
.faq details{border-bottom:1px solid var(--border);padding:.8rem 0}
.faq summary{cursor:pointer;font-weight:600}
.faq p{color:var(--sub);margin-top:.4rem}
.list{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:.5rem}
.list a{display:flex;justify-content:space-between;gap:.5rem;text-decoration:none;color:var(--text);background:var(--bg2);
border:1px solid var(--border);border-radius:9px;padding:.6rem .8rem;font-size:.88rem}
.list a:hover{border-color:var(--orange-border)}
.support{margin-top:2.5rem;border:1px solid var(--orange-border);background:var(--orange-bg);border-radius:var(--radius);padding:1.2rem}
.support h2{margin:0 0 .3rem;font-size:1.1rem}
.support p{color:var(--sub);font-size:.9rem}
.support .cta-row{margin-bottom:0}
.tg{background:#229ED9!important;color:#fff!important;border:none!important}
footer{border-top:1px solid var(--border);padding:1.5rem 1rem;text-align:center;font-size:.78rem;color:var(--muted)}
footer a{color:var(--muted)}
small,.note{font-size:.78rem;color:var(--muted)}
"""

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800&family=DM+Mono:wght@400;500&display=swap" rel="stylesheet">')

GA = ('<script async src="https://www.googletagmanager.com/gtag/js?id=G-H5D1JNW6R1"></script>'
      "<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}"
      "gtag('js',new Date());gtag('config','G-H5D1JNW6R1');"
      # Traccia i click su donazioni / dashboard / telegram come eventi GA4
      "document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('a[data-ev]');"
      "if(a&&window.gtag)gtag('event',a.getAttribute('data-ev'),{link_url:a.href});});</script>")


def pagina(titolo, descrizione, canonical, corpo, jsonld=(), og_type="website"):
    ld = "".join(f'<script type="application/ld+json">{json.dumps(j, ensure_ascii=False)}</script>' for j in jsonld)
    return f"""<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{e(titolo)}</title>
<meta name="description" content="{e(descrizione)}">
<link rel="canonical" href="{e(canonical)}">
<meta property="og:title" content="{e(titolo)}">
<meta property="og:description" content="{e(descrizione)}">
<meta property="og:url" content="{e(canonical)}">
<meta property="og:type" content="{og_type}">
<meta property="og:image" content="{SITE}/icons/icon-512.png">
<meta property="og:locale" content="it_IT">
<meta name="theme-color" content="#ff8c00">
<link rel="icon" href="/icons/icon-192.png">
<link rel="manifest" href="/manifest.json">
{FONTS}
{GA}
{ld}
<style>{CSS}</style>
</head>
<body>
<nav>
  <a class="logo" href="/">🅿 ParkPulse</a>
  <div class="nav-links">
    <a href="/bologna/" class="hide-sm">Bologna</a>
    <a href="/torino/" class="hide-sm">Torino</a>
    <a href="/firenze/" class="hide-sm">Firenze</a>
    <a href="/osservatorio/">Osservatorio</a>
    <a href="{DASHBOARD}" class="btn" data-ev="apri_dashboard">Posti liberi ora</a>
  </div>
</nav>
<main>
{corpo}
</main>
<footer>
  <p>© {date.today().year} ParkPulse — progetto indipendente · Dati open data di
  <a href="{CITTA['Bologna']['fonte_url']}">Comune di Bologna</a>,
  <a href="{CITTA['Torino']['fonte_url']}">5T Torino</a>,
  <a href="{CITTA['Firenze']['fonte_url']}">Comune di Firenze</a></p>
  <p style="margin-top:.4rem"><a href="/osservatorio/#metodo">Metodologia</a> ·
  <a href="/data/parkpulse-stats.json">Open data (CC BY 4.0)</a> ·
  <a href="{TELEGRAM}">Telegram</a> · <a href="mailto:{EMAIL}">{EMAIL}</a> ·
  <a href="{DONAZIONE}" data-ev="donazione_click">Sostieni il progetto</a></p>
</footer>
</body>
</html>
"""


def box_sostegno(contesto=""):
    return f"""
<section class="support">
  <h2>☕ ParkPulse è gratuito, indipendente e senza pubblicità</h2>
  <p>Raccogliamo e analizziamo i dati ogni 15 minuti, tutti i giorni. {contesto}Se ti ha fatto
  risparmiare anche solo un giro dell'isolato, puoi aiutarci a coprire i costi di server e database.</p>
  <div class="cta-row">
    <a class="cta" href="{DONAZIONE}/3EUR" data-ev="donazione_click">Offrimi un caffè · 3 €</a>
    <a class="cta sec" href="{DONAZIONE}/10EUR" data-ev="donazione_click">Sostieni con 10 €</a>
    <a class="cta sec tg" href="{TELEGRAM}" data-ev="telegram_click">✈️ Ricevi gli aggiornamenti su Telegram</a>
  </div>
</section>"""


def tabella_heat(p):
    righe = []
    testa = "".join(f"<th>{h}</th>" for h in ORE_GRIGLIA)
    for d in ORDINE_SETTIMANA:
        celle = []
        for h in ORE_GRIGLIA:
            c = p["grid"].get((d, h))
            if not c or c["n"] < 2:
                celle.append('<td class="nd">·</td>')
            else:
                o = c["occ"]
                celle.append(f'<td style="background:{colore_cella(o)}" '
                             f'title="{GIORNI[d]} {ora(h)}: {o:.0f}% occupato">{o:.0f}</td>')
        righe.append(f'<tr><th class="d" scope="row">{GIORNI_BREVI[d]}</th>{"".join(celle)}</tr>')
    return f"""
<div class="heat-wrap"><table class="heat">
<caption class="note" style="caption-side:bottom;text-align:left;padding:.3rem .5rem">
Occupazione media (%) per giorno e ora — ora italiana, ultimi {p['giorni']} giorni</caption>
<thead><tr><th></th>{testa}</tr></thead>
<tbody>{''.join(righe)}</tbody></table></div>
<div class="legend"><span>libero</span><span class="bar"></span><span>pieno</span></div>"""


def genera_pagina_parcheggio(p, fratelli, oggi):
    c = p["citta"]
    nome = p["nome_leggibile"]
    url = f"{SITE}/parcheggi/{p['slug']}"
    dash = f"{DASHBOARD}/?citta={c}"
    frasi = frasi_parcheggio(p)
    fer = p["profili"]["feriali"]
    cls, lab = livello(p["media_feriale"])
    titolo = f"Parcheggio {nome} {c}: orari migliori e posti liberi | ParkPulse"
    if fer["picco"] and fer["minimo"]:
        descr = (f"Quando trovare posto al parcheggio {nome} di {c}: picco feriale alle {ora(fer['picco'][0])} "
                 f"({fer['picco'][1]:.0f}%), più libero verso le {ora(fer['minimo'][0])}. "
                 f"{p['totali']} posti, dati ufficiali ogni 15 minuti.")
    else:
        descr = f"Posti liberi e orari migliori al parcheggio {nome} di {c}. Dati ufficiali ogni 15 minuti."

    kpi = f"""
<div class="kpis">
  <div class="kpi"><div class="v">{num(p['totali'])}</div><div class="l">posti totali</div></div>
  <div class="kpi"><div class="v {cls}">{(p['media_feriale'] or 0):.0f}%</div><div class="l">occupazione media feriale (8–21)</div></div>
  <div class="kpi"><div class="v">{ora(fer['picco'][0]) if fer['picco'] else '—'}</div><div class="l">ora di punta nei feriali</div></div>
  <div class="kpi"><div class="v">{p['pct_pieno']:.0f}%</div><div class="l">rilevazioni con parcheggio pieno</div></div>
</div>"""

    mappa = ""
    if p["lat"] and p["lon"]:
        g = f"https://www.google.com/maps/dir/?api=1&destination={p['lat']},{p['lon']}&travelmode=driving"
        w = f"https://waze.com/ul?ll={p['lat']},{p['lon']}&navigate=yes"
        mappa = (f'<a class="cta sec" href="{g}" data-ev="naviga_maps">🗺 Google Maps</a>'
                 f'<a class="cta sec" href="{w}" data-ev="naviga_waze">Waze</a>')

    altri = "".join(
        f'<a href="/parcheggi/{f["slug"]}"><span>{e(f["nome_leggibile"])}</span>'
        f'<span class="{livello(f["media_feriale"])[0]}">{(f["media_feriale"] or 0):.0f}%</span></a>'
        for f in fratelli if f["slug"] != p["slug"])

    faq = [
        (f"A che ora è più facile trovare posto al parcheggio {nome}?",
         (f"Nei giorni feriali, tra le 8 e le 21, il momento più tranquillo è verso le {ora(fer['minimo'][0])} "
          f"con un'occupazione media del {fer['minimo'][1]:.0f}%."
          + (f" Le fasce più favorevoli sono {fasce(p['consigliati'])}." if p['consigliati'] else ""))
         if fer["minimo"] else "Controlla la disponibilità in tempo reale sulla dashboard ParkPulse."),
        (f"Quando è più pieno il parcheggio {nome}?",
         (f"Il picco nei feriali è verso le {ora(fer['picco'][0])} ({fer['picco'][1]:.0f}% di occupazione media)"
          + (f"; il giorno più difficile è {giorno_art(p['giorno_critico'][0])}." if p['giorno_critico'] else "."))
         if fer["picco"] else "Non ci sono ancora abbastanza dati."),
        (f"Quanti posti ha il parcheggio {nome} di {c}?",
         f"Il parcheggio {nome} ha {num(p['totali'])} posti auto secondo i dati ufficiali."),
        (f"Come vedere i posti liberi adesso al parcheggio {nome}?",
         "Apri la dashboard gratuita di ParkPulse: mostra i posti liberi in tempo reale, aggiornati "
         "dalle fonti ufficiali, con navigazione diretta su Google Maps e Waze."),
    ]
    faq_html = "".join(f"<details><summary>{e(q)}</summary><p>{e(a)}</p></details>" for q, a in faq)

    corpo = f"""
<div class="crumbs"><a href="/">ParkPulse</a> › <a href="/{CITTA[c]['slug']}/">Parcheggi {c}</a> › {e(nome)}</div>
<span class="tag">Parcheggio · {c}</span>
<h1>Parcheggio {e(nome)} a {c}: quando trovare posto</h1>
<p class="lead">Orari migliori e peggiori calcolati su <strong>{num(p['rilevazioni'])} rilevazioni reali</strong>
negli ultimi {p['giorni']} giorni, dai dati ufficiali di {e(CITTA[c]['fonte'])}.</p>
<div class="cta-row">
  <a class="cta" href="{dash}" data-ev="apri_dashboard">Vedi i posti liberi adesso →</a>
  {mappa}
</div>
<p class="meta">Statistiche aggiornate il {oggi.strftime('%d/%m/%Y')} · posti liberi in tempo reale nella dashboard</p>
{kpi}

<h2>Quando conviene andare</h2>
<div class="box">{''.join(f'<p>{x}</p>' for x in frasi)}</div>

<h2>Occupazione per giorno e ora</h2>
{tabella_heat(p)}

<h2>Domande frequenti</h2>
<div class="faq">{faq_html}</div>

<h2>Altri parcheggi a {c}</h2>
<p class="note" style="margin-bottom:.6rem">Occupazione media nei feriali, 8–21</p>
<div class="list">{altri}</div>
<p style="margin-top:1rem"><a href="/osservatorio/#{CITTA[c]['slug']}">Classifica completa dei parcheggi di {c} →</a></p>
{box_sostegno()}
"""
    jsonld = [
        {"@context": "https://schema.org", "@type": "ParkingFacility", "name": f"Parcheggio {nome}",
         "url": url,
         "address": {"@type": "PostalAddress", "addressLocality": c, "addressCountry": "IT"},
         **({"geo": {"@type": "GeoCoordinates", "latitude": p["lat"], "longitude": p["lon"]}} if p["lat"] else {}),
         "amenityFeature": {"@type": "LocationFeatureSpecification", "name": "Posti auto", "value": p["totali"]}},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "ParkPulse", "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": f"Parcheggi {c}", "item": f"{SITE}/{CITTA[c]['slug']}/"},
            {"@type": "ListItem", "position": 3, "name": f"Parcheggio {nome}", "item": url}]},
        {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]},
    ]
    return pagina(titolo, descr, url, corpo, jsonld)


def indice_citta(lista):
    """Indice di saturazione: occupazione media feriale 8–21 pesata sulla capacità."""
    v = [(p["media_feriale"], p["totali"]) for p in lista if p["media_feriale"] is not None]
    if not v:
        return None
    return sum(o * t for o, t in v) / sum(t for _, t in v)


def ora_critica_citta(lista):
    best = None
    for d in FERIALI + [6, 0]:
        for h in ORE_GIORNO:
            vals = [(p["grid"][(d, h)]["occ"], p["totali"]) for p in lista if (d, h) in p["grid"]]
            if len(vals) < max(1, len(lista) // 2):
                continue
            m = sum(o * t for o, t in vals) / sum(t for _, t in vals)
            if best is None or m > best[2]:
                best = (d, h, m)
    return best


def tabella_classifica(lista):
    righe = []
    for i, p in enumerate(lista, 1):
        fer = p["profili"]["feriali"]
        cls, _ = livello(p["media_feriale"])
        righe.append(
            f"<tr><td class='n'>{i}</td>"
            f"<td><a href='/parcheggi/{p['slug']}'>{e(p['nome_leggibile'])}</a></td>"
            f"<td class='n'>{num(p['totali'])}</td>"
            f"<td class='n'><span class='pill {cls}'>{(p['media_feriale'] or 0):.0f}%</span></td>"
            f"<td class='n'>{ora(fer['picco'][0]) if fer['picco'] else '—'}</td>"
            f"<td class='n'>{p['pct_pieno']:.0f}%</td>"
            f"<td>{fasce(p['consigliati']) or '<span class=note>quasi sempre pieno</span>'}</td></tr>")
    return f"""<div class="rank-wrap"><table class="rank">
<thead><tr><th>#</th><th>Parcheggio</th><th>Posti</th><th>Occ. media</th><th>Ora di punta</th><th>Pieno</th><th>Quando andare (feriali)</th></tr></thead>
<tbody>{''.join(righe)}</tbody></table></div>"""


def genera_osservatorio(parcheggi, tot, oggi):
    per_citta = {c: [p for p in parcheggi if p["citta"] == c] for c in CITTA}
    sezioni, riassunto = [], []
    for c, lista in per_citta.items():
        if not lista:
            continue
        idx = indice_citta(lista)
        crit = ora_critica_citta(lista)
        top = lista[0]
        posti = sum(p["totali"] for p in lista)
        cls, _ = livello(idx)
        riassunto.append(f"""<div class="kpi"><div class="l">{c}</div>
<div class="v {cls}">{idx:.0f}%</div><div class="l">indice di saturazione · {len(lista)} parcheggi</div></div>""")
        crit_txt = (f"Il momento più critico in città è <strong>{giorno_art(crit[0])} alle {ora(crit[1])}</strong> "
                    f"({crit[2]:.0f}% di occupazione media pesata). ") if crit else ""
        sezioni.append(f"""
<h2 id="{CITTA[c]['slug']}">{c}</h2>
<p>A {c} ParkPulse monitora <strong>{len(lista)} parcheggi</strong> per <strong>{num(posti)} posti</strong>.
L'indice di saturazione nei giorni feriali è del <strong>{idx:.0f}%</strong>. {crit_txt}
Il parcheggio più sotto pressione è <a href="/parcheggi/{top['slug']}">{e(top['nome_leggibile'])}</a>
({(top['media_feriale'] or 0):.0f}% di occupazione media, pieno nel {top['pct_pieno']:.0f}% delle rilevazioni).</p>
<div style="margin-top:.8rem">{tabella_classifica(lista)}</div>
<p class="note" style="margin-top:.4rem">Fonte: {e(CITTA[c]['fonte'])}. <a href="/{CITTA[c]['slug']}/">Pagina {c}</a> ·
<a href="{DASHBOARD}/?citta={c}" data-ev="apri_dashboard">posti liberi in tempo reale</a></p>""")

    dal = str(tot.get("primo") or "")[:10]
    dal_txt = datetime.strptime(dal, "%Y-%m-%d").strftime("%d/%m/%Y") if dal else "—"
    titolo = "Osservatorio parcheggi Bologna, Torino e Firenze — dati e classifiche | ParkPulse"
    descr = ("Quanto sono pieni i parcheggi di Bologna, Torino e Firenze? Indice di saturazione, "
             "classifiche, ore di punta e orari migliori calcolati su dati ufficiali ogni 15 minuti. Open data CC BY 4.0.")
    corpo = f"""
<span class="tag">Osservatorio · aggiornato il {oggi.strftime('%d/%m/%Y')}</span>
<h1>Osservatorio ParkPulse sui parcheggi urbani</h1>
<p class="lead">Quanto sono pieni i parcheggi in struttura di Bologna, Torino e Firenze, a che ora e in quali giorni.
Statistiche indipendenti calcolate su <strong>{num(tot['n'])} rilevazioni</strong> raccolte dal {dal_txt}
dalle fonti open data ufficiali, aggiornate ogni giorno.</p>
<div class="kpis">{''.join(riassunto)}</div>
<p class="note" style="margin-top:.5rem">Indice di saturazione = occupazione media nei giorni feriali tra le 8 e le 21,
pesata sul numero di posti di ciascun parcheggio. Ultimi {GIORNI_FINESTRA} giorni.</p>
{''.join(sezioni)}

<h2 id="metodo">Metodologia</h2>
<div class="box">
<p>Ogni 15 minuti ParkPulse interroga le API open data ufficiali e registra posti liberi e posti totali
di ciascun parcheggio. L'<strong>occupazione</strong> è 1 − posti liberi / posti totali. Le medie per giorno e ora sono
calcolate sugli ultimi {GIORNI_FINESTRA} giorni, in ora italiana. Un parcheggio è considerato <strong>pieno</strong>
quando ha il 5% o meno di posti liberi. Sono esclusi i parcheggi con meno di {MIN_RILEVAZIONI} rilevazioni o senza dati negli
ultimi {ATTIVO_ENTRO_GIORNI} giorni e le rilevazioni incoerenti (posti liberi negativi o superiori al totale).</p>
<p>Per Firenze l'API non fornisce la capacità: usiamo la capienza dichiarata dal gestore; i parcheggi con capienza
non nota non sono inclusi. Eventi, chiusure e guasti dei sensori possono influire sui dati.</p>
</div>

<h2 id="dati">Dati aperti e come citarci</h2>
<div class="box">
<p>I dati aggregati sono liberamente riutilizzabili con licenza
<a href="https://creativecommons.org/licenses/by/4.0/deed.it">CC BY 4.0</a>:
<a href="/data/parkpulse-stats.json">parkpulse-stats.json</a> ·
<a href="/data/parkpulse-orari.csv">parkpulse-orari.csv</a> (occupazione media giorno × ora per parcheggio).</p>
<p>Citazione suggerita: <em>“Fonte: Osservatorio ParkPulse (parkpulse.it) su dati open data di Comune di Bologna,
5T Torino e Comune di Firenze”</em>.</p>
<p>Giornalisti, ricercatori, aziende e amministrazioni: per serie storiche complete, analisi su misura o accesso API
scrivete a <a href="mailto:{EMAIL}?subject=Osservatorio%20ParkPulse">{EMAIL}</a>.</p>
</div>
{box_sostegno("L'osservatorio è e resterà gratuito. ")}
"""
    jsonld = [{
        "@context": "https://schema.org", "@type": "Dataset",
        "name": "Osservatorio ParkPulse — occupazione dei parcheggi di Bologna, Torino e Firenze",
        "description": descr, "url": f"{SITE}/osservatorio/",
        "license": "https://creativecommons.org/licenses/by/4.0/",
        "isAccessibleForFree": True, "inLanguage": "it",
        "temporalCoverage": f"{dal}/{oggi.isoformat()}" if dal else None,
        "spatialCoverage": [{"@type": "Place", "name": c} for c in CITTA],
        "creator": {"@type": "Organization", "name": "ParkPulse", "url": SITE},
        "dateModified": oggi.isoformat(),
        "distribution": [
            {"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": f"{SITE}/data/parkpulse-stats.json"},
            {"@type": "DataDownload", "encodingFormat": "text/csv", "contentUrl": f"{SITE}/data/parkpulse-orari.csv"}],
    }]
    return pagina(titolo, descr, f"{SITE}/osservatorio/", corpo, jsonld)


def blocco_citta(c, lista):
    """Sezione automatica inserita nelle pagine di città (bologna/, torino/, firenze/)."""
    if not lista:
        return ""
    idx = indice_citta(lista)
    righe = "".join(
        f'<a href="/parcheggi/{p["slug"]}" style="display:flex;justify-content:space-between;gap:.5rem;'
        f'padding:.65rem .2rem;border-bottom:1px solid #1a1a24;color:#e8e6e0;text-decoration:none">'
        f'<span>{e(p["nome_leggibile"])}</span><span style="font-family:DM Mono,monospace;color:#999">'
        f'{(p["media_feriale"] or 0):.0f}% · punta {ora(p["profili"]["feriali"]["picco"][0]) if p["profili"]["feriali"]["picco"] else "—"}'
        f'</span></a>' for p in lista)
    return f"""<!-- PP:AUTO:START — sezione generata da genera_sito.py, non modificare a mano -->
<section id="orari">
  <div class="section-label">Dati reali</div>
  <h2>Orari migliori per parcheggio</h2>
  <p style="color:#888;font-size:.9rem;margin:.4rem 0 1rem">Indice di saturazione feriale di {c}: <b style="color:#ff8c00">{idx:.0f}%</b>.
  Occupazione media nei feriali (8–21) e ora di punta, calcolate sullo storico ParkPulse. Tocca un parcheggio per il dettaglio ora per ora.</p>
  <div>{righe}</div>
  <p style="margin-top:1rem"><a href="/osservatorio/#{CITTA[c]['slug']}" style="color:#ff8c00">Classifica completa nell'Osservatorio →</a></p>
</section>
<hr class="divider">
<!-- PP:AUTO:END -->
"""


def aggiorna_marker(testo, valori):
    """Sostituisce il contenuto di <span data-pp="chiave">…</span>."""
    for k, v in valori.items():
        testo = re.sub(rf'(<span data-pp="{re.escape(k)}">)[^<]*(</span>)', rf"\g<1>{v}\g<2>", testo)
    return testo


def arrotonda_giu(n):
    if n >= 100_000:
        return num(n // 10_000 * 10_000) + "+"
    if n >= 10_000:
        return num(n // 1_000 * 1_000) + "+"
    return num(n)


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def scrivi(path, contenuto):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(contenuto)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", help="usa un database SQLite locale invece di Turso")
    ap.add_argument("--out", default=".", help="cartella di output (default: repo)")
    ap.add_argument("--oggi", help="data di riferimento YYYY-MM-DD (test)")
    args = ap.parse_args()

    if args.sqlite:
        src = SQLiteSource(args.sqlite)
    else:
        src = TursoSource(os.environ["TURSO_URL"], os.environ["TURSO_TOKEN"])

    oggi_utc = (datetime.strptime(args.oggi, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                if args.oggi else datetime.now(timezone.utc))
    oggi = oggi_utc.date()

    griglia, sintesi, tot, info = carica(src, oggi_utc)
    parcheggi = calcola(griglia, sintesi, info, oggi_utc)
    print(f"Parcheggi con dati sufficienti: {len(parcheggi)} — rilevazioni totali: {tot['n']}")
    if len(parcheggi) < 3:
        # Protezione: se Turso non risponde o lo storico è vuoto non tocchiamo il sito.
        print("Dati insufficienti, nessun file modificato.")
        sys.exit(1)

    out = args.out
    per_citta = {c: [p for p in parcheggi if p["citta"] == c] for c in CITTA}

    # 1. Pagine parcheggio (e rimozione di quelle non più valide)
    dir_p = os.path.join(out, "parcheggi")
    os.makedirs(dir_p, exist_ok=True)
    generate = set()
    for p in parcheggi:
        fn = f"{p['slug']}.html"
        scrivi(os.path.join(dir_p, fn), genera_pagina_parcheggio(p, per_citta[p["citta"]], oggi))
        generate.add(fn)
    for fn in os.listdir(dir_p):
        if fn not in generate and (fn.startswith("parcheggio-") or fn == "Test"):
            os.remove(os.path.join(dir_p, fn))

    # 2. Osservatorio
    scrivi(os.path.join(out, "osservatorio", "index.html"), genera_osservatorio(parcheggi, tot, oggi))

    # 3. Open data
    stats = {
        "fonte": "Osservatorio ParkPulse — https://parkpulse.it/osservatorio/",
        "licenza": "CC BY 4.0 — https://creativecommons.org/licenses/by/4.0/",
        "aggiornato": oggi.isoformat(),
        "finestra_giorni": GIORNI_FINESTRA,
        "rilevazioni_totali": tot["n"],
        "citta": {c: {"parcheggi": len(lst), "posti": sum(p["totali"] for p in lst),
                      "indice_saturazione_feriale": round(indice_citta(lst), 1) if lst else None}
                  for c, lst in per_citta.items()},
        "parcheggi": [{
            "citta": p["citta"], "nome": p["nome"], "url": f"{SITE}/parcheggi/{p['slug']}",
            "posti": p["totali"], "lat": p["lat"], "lon": p["lon"],
            "rilevazioni": p["rilevazioni"], "giorni": p["giorni"],
            "occupazione_media_feriale_8_21": round(p["media_feriale"], 1) if p["media_feriale"] is not None else None,
            "ora_punta_feriale": p["profili"]["feriali"]["picco"][0] if p["profili"]["feriali"]["picco"] else None,
            "percentuale_rilevazioni_pieno": round(p["pct_pieno"], 1),
            "occupazione_media_per_giorno_ora": {
                GIORNI_BREVI[d].lower(): {str(h): round(p["grid"][(d, h)]["occ"], 1)
                                          for h in range(24) if (d, h) in p["grid"]}
                for d in ORDINE_SETTIMANA},
        } for p in parcheggi],
    }
    scrivi(os.path.join(out, "data", "parkpulse-stats.json"), json.dumps(stats, ensure_ascii=False, indent=1))
    os.makedirs(os.path.join(out, "data"), exist_ok=True)
    with open(os.path.join(out, "data", "parkpulse-orari.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["citta", "parcheggio", "giorno", "ora", "occupazione_media_pct", "rilevazioni"])
        for p in parcheggi:
            for d in ORDINE_SETTIMANA:
                for h in range(24):
                    c = p["grid"].get((d, h))
                    if c:
                        w.writerow([p["citta"], p["nome"], GIORNI[d], h, round(c["occ"], 1), c["n"]])

    # 4. Pagine città: blocco automatico + numeri
    for c, lst in per_citta.items():
        path = os.path.join(out, CITTA[c]["slug"], "index.html")
        src_path = path if os.path.exists(path) else os.path.join(CITTA[c]["slug"], "index.html")
        if not os.path.exists(src_path):
            continue
        t = open(src_path, encoding="utf-8").read()
        blocco = blocco_citta(c, lst)
        if "<!-- PP:AUTO:START" in t:
            t = re.sub(r"<!-- PP:AUTO:START.*?<!-- PP:AUTO:END -->\n?", lambda m: blocco, t, flags=re.S)
        elif "<!-- FAQ -->" in t:
            t = t.replace("<!-- FAQ -->", blocco + "\n<!-- FAQ -->", 1)
        scrivi(path, t)

    # 5. Home: numeri reali
    home = os.path.join(out, "index.html")
    home_src = home if os.path.exists(home) else "index.html"
    if os.path.exists(home_src):
        t = open(home_src, encoding="utf-8").read()
        valori = {"misurazioni": arrotonda_giu(tot["n"]), "parcheggi": str(len(parcheggi))}
        for c, lst in per_citta.items():
            valori[f"{CITTA[c]['slug']}-n"] = str(len(lst))
            valori[f"{CITTA[c]['slug']}-posti"] = num(sum(p["totali"] for p in lst))
        scrivi(home, aggiorna_marker(t, valori))

    # 6. Sitemap
    urls = [(f"{SITE}/", "1.0"), (f"{SITE}/osservatorio/", "0.9")]
    urls += [(f"{SITE}/{CITTA[c]['slug']}/", "0.9") for c in CITTA]
    urls += [(f"{SITE}/parcheggi/{p['slug']}", "0.7") for p in parcheggi]
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    xml += [f"  <url><loc>{u}</loc><lastmod>{oggi.isoformat()}</lastmod><priority>{pr}</priority></url>"
            for u, pr in urls]
    xml.append("</urlset>")
    scrivi(os.path.join(out, "sitemap.xml"), "\n".join(xml) + "\n")

    print(f"Generati: {len(parcheggi)} pagine parcheggio, osservatorio, open data, sitemap ({len(urls)} URL)")


if __name__ == "__main__":
    main()
