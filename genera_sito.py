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
ANALISI = "https://parcheggi-automazione.streamlit.app"   # vecchia dashboard: analisi storica e CSV
DONAZIONE = "https://paypal.me/parkpulse"
TELEGRAM = "https://t.me/parkpulse_it_bot"
EMAIL = "info@parkpulse.it"

ORGANIZZAZIONE = {
    "@context": "https://schema.org", "@type": "Organization", "@id": SITE + "/#org", "name": "ParkPulse",
    "url": SITE + "/", "logo": SITE + "/icons/icon-512.png", "email": EMAIL,
    "description": "Progetto indipendente che pubblica i posti liberi dei parcheggi italiani dai dati open data ufficiali.",
    "sameAs": [TELEGRAM],
}

GIORNI_FINESTRA = 120      # giorni di storico usati per le statistiche
MIN_RILEVAZIONI = 40       # sotto questa soglia non pubblichiamo la pagina del parcheggio
MIN_N_ORA = 2              # rilevazioni minime perché una media oraria sia mostrata
MIN_N_CRITICO = 6          # rilevazioni minime per cella giorno×ora nel «momento più critico» della città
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
    # Dati Firenze Parcheggi pubblicati dal Comune con licenza CC-BY 4.0 (attribuzione obbligatoria)
    "Firenze": {"slug": "firenze", "fonte": "Comune di Firenze — Open Data (dati Firenze Parcheggi, CC-BY 4.0)",
                "fonte_url": "https://opendata.comune.fi.it/page_dataset_show?id=dati-in-tempo-reale-sui-posti-liberi-nei-parcheggi-di-firenze-posti-liberi"},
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


def al(x, strong=False, prep="al"):
    """Preposizione articolata davanti a una percentuale: «al 47%», «all'85%», «dell'11%»."""
    r = round(x)
    v = f"<strong>{r}%</strong>" if strong else f"{r}%"
    return (prep + "l'" if str(r).startswith("8") or r == 11 else prep + " ") + v


def del_(x, strong=False):
    return al(x, strong, "del")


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


def media_pesata(celle, min_n=1):
    n = sum(c["n"] for c in celle)
    if not n or n < min_n:
        return None
    return sum(c["occ"] * c["n"] for c in celle) / n


def profilo_orario(grid, dows):
    """Occupazione media per ora (0–23) sui giorni indicati; None se dati insufficienti."""
    out = []
    for h in range(24):
        m = media_pesata([grid[(d, h)] for d in dows if (d, h) in grid], MIN_N_ORA)
        out.append(round(m, 1) if m is not None else None)
    return out


FONTI_FERME = set()   # città con almeno un parcheggio dalla serie piatta (fonte bloccata)

# Data nota di interruzione della fonte, mostrata solo finché la città resta sospesa.
NOTE_SOSPENSIONE = {"Firenze": "dal 1° settembre 2026"}


def sospesa(c, catalogo_c):
    """Città senza dati affidabili: fonte bloccata o nessun parcheggio attivo nello storico.
    Torna attiva da sola appena lo storico contiene di nuovo dati reali."""
    return c in FONTI_FERME or not catalogo_c


def calcola(griglia, sintesi, info, oggi_utc):
    """Restituisce (parcheggi con statistiche sufficienti, catalogo di tutti i parcheggi attivi)."""
    limite_attivo = (oggi_utc - timedelta(days=ATTIVO_ENTRO_GIORNI)).strftime("%Y-%m-%d")
    info_map = {(r["citta"], r["nome"]): r for r in info}
    celle = {}
    for r in griglia:
        celle.setdefault((r["citta"], r["nome"]), []).append(
            {"dow": int(r["dow"]), "h": int(r["h"]), "occ": float(r["occ"]) * 100,
             "pieni": int(r["pieni"]), "n": int(r["n"])})

    parcheggi, catalogo = [], {c: [] for c in CITTA}
    piatti = set()
    for s in sintesi:
        chiave = (s["citta"], s["nome"])
        if s["citta"] not in CITTA or chiave not in celle:
            continue
        if str(s["ultimo"])[:10] < limite_attivo:
            continue
        cc = celle[chiave]
        grid = {(c["dow"], c["h"]): c for c in cc}
        inf = info_map.get(chiave, {})
        # Serie "piatta": la fonte ripete sempre lo stesso valore (es. Firenze bloccata da settembre 2026).
        # Non è un dato reale: il parcheggio viene escluso da statistiche e catalogo.
        valori = [c["occ"] for c in cc]
        # Un parcheggio sempre pieno (o sempre vuoto) per poche ore non basta: la città è "ferma"
        # solo se tutti i suoi parcheggi lo sono (controllo dopo il ciclo).
        if sum(c["n"] for c in cc) >= 20 and max(valori) - min(valori) < 1:
            piatti.add(s["citta"])
            continue
        voce = {
            "nome": s["nome"], "nome_leggibile": nome_leggibile(s["nome"]), "slug": None,
            "posti": int(inf.get("totali") or s["totali"]),
            "lat": inf.get("lat"), "lon": inf.get("lon"),
            "f": profilo_orario(grid, FERIALI), "we": profilo_orario(grid, [6, 0]),
        }
        catalogo[s["citta"]].append(voce)
        if int(s["n"]) < MIN_RILEVAZIONI or int(s["giorni"]) < MIN_GIORNI:
            continue
        voce["slug"] = slug_parcheggio(s["citta"], s["nome"])

        def media(dows, ore=ORE_GIORNO):
            return media_pesata([grid[(d, h)] for d in dows for h in ore if (d, h) in grid])

        def picco_e_minimo(dows):
            per_ora = []
            for h in ORE_GIORNO:
                m = media_pesata([grid[(d, h)] for d in dows if (d, h) in grid], MIN_N_ORA)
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

        # Orari consigliati nei feriali: ore 7–21 con occupazione < 70%
        consigliati = []
        for h in range(7, 22):
            m = media_pesata([grid[(d, h)] for d in FERIALI if (d, h) in grid], MIN_N_ORA)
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
            "profilo_f": voce["f"], "profilo_we": voce["we"],
        })
        voce["n"] = int(s["n"])
        if profili["feriali"]["media"] is not None:
            voce["media"] = round(profili["feriali"]["media"])
        if profili["feriali"]["picco"]:
            voce["punta"] = profili["feriali"]["picco"][0]

    parcheggi.sort(key=lambda p: (p["citta"], -(p["media_feriale"] or 0)))
    for c in catalogo:
        catalogo[c].sort(key=lambda v: v["nome_leggibile"])
    FONTI_FERME.update(c for c in piatti if not catalogo.get(c))
    return parcheggi, catalogo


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
# TEMPLATE HTML (stile in assets/style.css, logica live in assets/app.js)
# ─────────────────────────────────────────────
def _versione(path):
    """Hash breve del file, per forzare l'aggiornamento della cache del browser."""
    try:
        import hashlib
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:8]
    except OSError:
        return "1"


V_CSS = _versione(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "style.css"))
V_JS = _versione(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "app.js"))

# Google Analytics caricato dopo il "load": non rallenta il primo rendering (Core Web Vitals)
GA = ("<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}"
      "gtag('js',new Date());gtag('config','G-H5D1JNW6R1');"
      "addEventListener('load',function(){setTimeout(function(){var s=document.createElement('script');s.async=1;"
      "s.src='https://www.googletagmanager.com/gtag/js?id=G-H5D1JNW6R1';document.head.appendChild(s)},1500)});</script>")


def nav(attiva=""):
    """Barra in alto (logo + bot Telegram). Su smartphone le città diventano una barra in basso, a portata di pollice."""
    voci = [("/bologna/", "Bologna"), ("/torino/", "Torino"), ("/firenze/", "Firenze"), ("/osservatorio/", "Osservatorio")]
    corrente = ' aria-current="page"'
    links = "".join(f'<a href="{u}"{corrente if attiva == t else ""}>{t}</a>' for u, t in voci)
    return (f'<header class="topnav"><a class="logo" href="/" aria-label="ParkPulse, home">'
            f'<span class="logo-p" aria-hidden="true">P</span>ParkPulse</a>'
            f'<nav class="nav-links" aria-label="Sezioni">{links}</nav>'
            f'<a class="nav-dash" href="{TELEGRAM}" data-ev="telegram_click" target="_blank" rel="noopener">Bot Telegram</a></header>')


def pagina(titolo, descrizione, canonical, corpo, jsonld=(), body_attrs="", attiva="", stretta=False, robots=""):
    ld = "".join(f'<script type="application/ld+json">{json.dumps(j, ensure_ascii=False)}</script>' for j in jsonld)
    return f"""<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>{e(titolo)}</title>
<meta name="description" content="{e(descrizione)}">
<link rel="canonical" href="{e(canonical)}">
{f'<meta name="robots" content="{robots}">' if robots else ''}
<meta property="og:title" content="{e(titolo)}">
<meta property="og:description" content="{e(descrizione)}">
<meta property="og:url" content="{e(canonical)}">
<meta property="og:type" content="website">
<meta property="og:image" content="{SITE}/icons/og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:site_name" content="ParkPulse">
<meta name="twitter:card" content="summary_large_image">
<meta property="og:locale" content="it_IT">
<meta name="theme-color" content="#ff8c00">
<meta name="color-scheme" content="light dark">
<link rel="icon" href="/icons/icon-192.png">
<link rel="apple-touch-icon" href="/icons/icon-192.png">
<link rel="manifest" href="/manifest.json">
<link rel="stylesheet" href="/assets/style.css?v={V_CSS}">
{GA}
{ld}
</head>
<body {body_attrs}>
{nav(attiva)}
<main{' class="narrow"' if stretta else ''}>
{corpo}
</main>
<footer>
  <p>© {date.today().year} ParkPulse — progetto indipendente · Dati open data di
  <a href="{CITTA['Bologna']['fonte_url']}">Comune di Bologna</a>,
  <a href="{CITTA['Torino']['fonte_url']}">5T Torino</a>,
  <a href="{CITTA['Firenze']['fonte_url']}">Comune di Firenze</a></p>
  <nav class="foot-links" aria-label="Link utili">
  <a href="/bologna/">Parcheggi Bologna</a><a href="/torino/">Parcheggi Torino</a><a href="/firenze/">Parcheggi Firenze</a>
  <a href="/osservatorio/">Osservatorio</a><a href="/osservatorio/#metodo">Metodologia</a><a href="/osservatorio/#dati">Open data</a>
  <a href="{ANALISI}" data-ev="dashboard_click" title="Ospitata su Streamlit: se non è stata usata di recente si avvia in circa 30 secondi">Analisi storica e CSV (avvio ~30 s)</a><a href="{TELEGRAM}" data-ev="telegram_click">Telegram</a>
  <a href="mailto:{EMAIL}">{EMAIL}</a><a href="{DONAZIONE}/3EUR" data-ev="donazione_click">Sostieni il progetto</a></nav>
</footer>
<script src="/assets/app.js?v={V_JS}" defer></script>
</body>
</html>
"""


def box_sostegno(contesto=""):
    return f"""
<section class="support">
  <h2>Gratuito e indipendente</h2>
  <p>ParkPulse non ha pubblicità né registrazione. {contesto}Se ti ha fatto risparmiare un giro dell'isolato,
  un piccolo contributo copre server e database.</p>
  <div class="cta-row">
    <a class="cta" href="{DONAZIONE}/3EUR" data-ev="donazione_click">Offri un caffè · 3 €</a>
    <a class="cta sec" href="{DONAZIONE}/10EUR" data-ev="donazione_click">Sostieni con 10 €</a>
    <a class="cta sec" href="{TELEGRAM}" data-ev="telegram_click">Aggiornamenti su Telegram</a>
  </div>
</section>"""


def tabella_heat(p):
    righe = []
    testa = "".join(f"<th>{h}</th>" for h in ORE_GRIGLIA)
    for d in ORDINE_SETTIMANA:
        celle = []
        for h in ORE_GRIGLIA:
            c = p["grid"].get((d, h))
            if not c or c["n"] < MIN_N_ORA:
                celle.append('<td class="nd">·</td>')
            else:
                o = c["occ"]
                celle.append(f'<td style="background:{colore_cella(o)}" '
                             f'title="{GIORNI[d]} {ora(h)}: {o:.0f}% occupato">{o:.0f}</td>')
        righe.append(f'<tr><th class="d" scope="row">{GIORNI_BREVI[d]}</th>{"".join(celle)}</tr>')
    return f"""
<p class="note scorri">Scorri la tabella di lato per vedere tutte le ore →</p>
<div class="heat-wrap"><table class="heat">
<caption class="note" style="caption-side:bottom;text-align:left;padding:.3rem .5rem">
Occupazione media (%) per giorno e ora — ora italiana, ultimi {p['giorni']} giorni</caption>
<thead><tr><th></th>{testa}</tr></thead>
<tbody>{''.join(righe)}</tbody></table></div>
<div class="legend"><span>libero</span><span class="grad"></span><span>pieno</span></div>"""


def grafico_profilo(valori, titolo):
    barre, ore = [], []
    for h in ORE_GRIGLIA:
        v = valori[h]
        if v is None:
            barre.append('<div class="vuoto" style="height:4%" title="dati insufficienti"></div>')
        else:
            barre.append(f'<div style="height:{max(3, v):.0f}%;background:{colore_cella(v)}" '
                         f'title="{ora(h)}: {v:.0f}% occupato"></div>')
        ore.append(f"<span>{h if h % 3 == 0 else ''}</span>")
    return (f'<h3>{titolo}</h3><div class="profilo" role="img" aria-label="{e(titolo)}: occupazione media per ora">'
            f'{"".join(barre)}</div><div class="profilo-ore">{"".join(ore)}</div>')


def sezione_orari(p):
    """Griglia giorno×ora se abbastanza piena, altrimenti profilo orario feriali/weekend."""
    piene = sum(1 for d in range(7) for h in ORE_GRIGLIA
                if (d, h) in p["grid"] and p["grid"][(d, h)]["n"] >= MIN_N_ORA)
    if piene >= 0.6 * 7 * len(ORE_GRIGLIA):
        return "<h2>Occupazione per giorno e ora</h2>" + tabella_heat(p)
    return ("<h2>Occupazione media per ora</h2>"
            + grafico_profilo(p["profilo_f"], "Giorni feriali")
            + grafico_profilo(p["profilo_we"], "Sabato e domenica")
            + '<p class="note">Ora italiana. Il dettaglio giorno per giorno comparirà con l\'aumentare dei dati raccolti.</p>')


def distanza_km(a, b):
    from math import asin, cos, radians, sin, sqrt
    if not (a.get("lat") and a.get("lon") and b.get("lat") and b.get("lon")):
        return None
    la1, lo1, la2, lo2 = map(radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = sin((la2 - la1) / 2) ** 2 + cos(la1) * cos(la2) * sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(h))


def fmt_km(km):
    return f"{round(km * 1000 / 50) * 50} m" if km < 1 else f"{km:.1f} km".replace(".", ",")


def vicini_di(p, fratelli, n=6):
    """I parcheggi più vicini della stessa città (o i primi della lista se mancano le coordinate)."""
    altri = [(f, distanza_km(p, f)) for f in fratelli if f["slug"] != p["slug"]]
    if all(km is not None for _, km in altri):
        altri.sort(key=lambda x: x[1])
    return altri[:n]


# ─── Dettagli ufficiali dei parcheggi (indirizzo, orari, tariffe) ─────────────
# Firenze: dataset "posti liberi" del Comune (dati Firenze Parcheggi, CC-BY 4.0). Si scarica a ogni
# generazione; se non risponde si usa l'ultima copia salvata in data/dettagli_parcheggi.json.
FIRENZE_DETTAGLI_API = ("https://data.comune.fi.it/datastore/api/package_show"
                        "?id=dati-in-tempo-reale-sui-posti-liberi-nei-parcheggi-di-firenze-posti-liberi")
FIRENZE_DETTAGLI_GEOJSON = ("https://data.comune.fi.it/datastore/download.php"
                            "?id=6301&type=99&format=url&file_format=geojson&file_id=23101")
DETTAGLI = {}   # (citta, nome) -> dict


def _scarica_json(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "ParkPulseBot/2.0 (+https://parkpulse.it)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def carica_dettagli(out):
    """Riempie DETTAGLI e aggiorna la copia locale. Non blocca mai la generazione del sito."""
    copia = os.path.join(out, "data", "dettagli_parcheggi.json")
    dati = None
    try:
        url = FIRENZE_DETTAGLI_GEOJSON
        try:
            meta = _scarica_json(FIRENZE_DETTAGLI_API)
            url = next((r["url"] for r in (meta.get("result") or meta).get("resources") or []
                        if "geojson" in (r.get("format") or "").lower()), url)
        except Exception:  # noqa: BLE001
            pass
        geo = _scarica_json(url)
        dati = {"fonte": "Comune di Firenze — Open Data (dati Firenze Parcheggi, CC-BY 4.0)", "Firenze": {}}
        for f in geo.get("features") or []:
            pr = f.get("properties") or {}
            if pr.get("nome"):
                dati["Firenze"][pr["nome"]] = {
                    "indirizzo": (pr.get("indirizzo") or "").strip(),
                    "orario": (pr.get("orario_apertura") or "").strip(),
                    "tariffe": (pr.get("tariffe") or "").strip(),
                    "disabili": str(pr.get("posti_riservati_disabili") or "").strip(),
                    "posti": pr.get("posti_disponibili"),
                }
        if dati["Firenze"]:
            os.makedirs(os.path.dirname(copia), exist_ok=True)
            with open(copia, "w", encoding="utf-8") as fh:
                json.dump(dati, fh, ensure_ascii=False, indent=1, sort_keys=True)
    except Exception as ex:  # noqa: BLE001
        print(f"Dettagli Firenze non scaricati ({ex.__class__.__name__}): uso la copia locale")
        dati = None
    if dati is None and os.path.exists(copia):
        with open(copia, encoding="utf-8") as fh:
            dati = json.load(fh)
    for citta, voci in (dati or {}).items():
        if isinstance(voci, dict) and citta in CITTA:
            for nome, d in voci.items():
                DETTAGLI[(citta, nome)] = d


def sezione_dettagli(c, nome_orig, nome):
    d = DETTAGLI.get((c, nome_orig))
    if not d:
        return "", {}
    righe = []
    if d.get("indirizzo"):
        righe.append(("Indirizzo", e(d["indirizzo"])))
    if d.get("orario"):
        righe.append(("Orario", "aperto 24 ore su 24" if d["orario"].replace(" ", "") == "24/24h" else e(d["orario"])))
    if d.get("disabili") and d["disabili"] not in ("0", "None"):
        righe.append(("Posti riservati a persone con disabilità", e(d["disabili"])))
    tariffe = ""
    if d.get("tariffe"):
        tariffe = (f'<details class="tariffe"><summary>Tariffe</summary><pre>{e(d["tariffe"])}</pre></details>')
    html_ = (f'<h2>Informazioni sul parcheggio {e(nome)}</h2><div class="box"><dl class="info">'
             + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in righe) + f"</dl>{tariffe}"
             f'<p class="note">Fonte: {e(CITTA[c]["fonte"])}. Orari e tariffe possono cambiare: verifica sul posto.</p></div>')
    ld = {}
    if d.get("indirizzo"):
        ld["address"] = {"@type": "PostalAddress", "streetAddress": d["indirizzo"], "addressLocality": c, "addressCountry": "IT"}
    if d.get("orario", "").replace(" ", "") == "24/24h":
        ld["openingHours"] = "Mo-Su 00:00-23:59"
    return html_, ld


# Link di prenotazione per città (es. link affiliato a un servizio di parcheggi prenotabili).
# Vuoto = non mostrato. Basta incollare qui il proprio link e rigenerare il sito.
PRENOTA = {
    # "Torino": "https://…",
    # "Firenze": "https://…",
    # "Bologna": "https://…",
}
SOGLIA_SPESSO_PIENO = 75   # occupazione media feriale (%) oltre cui proponiamo alternative


def box_alternative(p, vicini):
    """Per i parcheggi spesso pieni: alternative vicine più libere ed eventuale prenotazione."""
    if (p["media_feriale"] or 0) < SOGLIA_SPESSO_PIENO:
        return ""
    alt = [(f, km) for f, km in vicini
           if f["media_feriale"] is not None and f["media_feriale"] <= p["media_feriale"] - 15
           and (km is None or km <= 1.5)][:3]
    prenota = PRENOTA.get(p["citta"], "")
    if not alt and not prenota:
        return ""
    voci = "".join(
        f'<a href="/parcheggi/{f["slug"]}" data-ev="alternativa_click"><span>{e(f["nome_leggibile"])}</span>'
        f'<span class="{livello(f["media_feriale"])[0]}">{f["media_feriale"]:.0f}%'
        + (f' · {fmt_km(km)}' if km is not None else '') + '</span></a>'
        for f, km in alt)
    btn = (f'<div class="cta-row"><a class="cta" href="{e(prenota)}" rel="sponsored noopener" target="_blank" '
           f'data-ev="prenota_click">Prenota un posto garantito</a></div>'
           '<p class="note">Link a un servizio esterno di prenotazione: se prenoti, ParkPulse può ricevere una piccola commissione.</p>'
           ) if prenota else ""
    return (f'<section class="box alternative" style="margin-top:.8rem"><h2>Spesso pieno: le alternative</h2>'
            f'<p>{e(p["nome_leggibile"])} è occupato in media {al(p["media_feriale"])} nei feriali. '
            f'Se adesso è pieno, questi parcheggi vicini sono di solito più liberi:</p>'
            + (f'<div class="list">{voci}</div>' if voci else '') + btn + '</section>')


def genera_pagina_parcheggio(p, fratelli, oggi):
    c = p["citta"]
    nome = p["nome_leggibile"]
    url = f"{SITE}/parcheggi/{p['slug']}"
    fer = p["profili"]["feriali"]
    cls, _ = livello(p["media_feriale"])
    titolo = f"Parcheggio {nome} {c}: posti liberi in tempo reale e orari migliori | ParkPulse"
    info_html, info_ld = sezione_dettagli(c, p["nome"], nome)
    if fer["picco"] and fer["minimo"]:
        descr = (f"Posti liberi in tempo reale al parcheggio {nome} di {c}. Ora di punta nei feriali "
                 f"{ora(fer['picco'][0])} ({fer['picco'][1]:.0f}%), più libero verso le {ora(fer['minimo'][0])}. "
                 f"{num(p['totali'])} posti, dati ufficiali.")
    else:
        descr = f"Posti liberi in tempo reale e orari migliori al parcheggio {nome} di {c}. Dati ufficiali."

    naviga = ""
    if p["lat"] and p["lon"]:
        g = f"https://www.google.com/maps/dir/?api=1&destination={p['lat']},{p['lon']}&travelmode=driving"
        w = f"https://waze.com/ul?ll={p['lat']},{p['lon']}&navigate=yes"
        naviga = (f'<a class="cta" href="{g}" data-ev="naviga_maps">Naviga con Google Maps</a>'
                  f'<a class="cta sec" href="{w}" data-ev="naviga_waze">Waze</a>')

    vicini = vicini_di(p, fratelli)
    altri = "".join(
        f'<a href="/parcheggi/{f["slug"]}"><span>{e(f["nome_leggibile"])}</span>'
        f'<span class="{livello(f["media_feriale"])[0]}">{(f["media_feriale"] or 0):.0f}%'
        + (f' · {fmt_km(km)}' if km is not None else '') + '</span></a>'
        for f, km in vicini)

    faq = [
        (f"A che ora è più facile trovare posto al parcheggio {nome}?",
         (f"Nei giorni feriali, tra le 8 e le 21, il momento più tranquillo è verso le {ora(fer['minimo'][0])} "
          f"con un'occupazione media del {fer['minimo'][1]:.0f}%."
          + (f" Le fasce più favorevoli sono {fasce(p['consigliati'])}." if p['consigliati'] else ""))
         if fer["minimo"] else "Controlla i posti liberi in tempo reale su ParkPulse prima di partire."),
        (f"Quando è più pieno il parcheggio {nome}?",
         (f"Il picco nei feriali è verso le {ora(fer['picco'][0])} ({fer['picco'][1]:.0f}% di occupazione media)"
          + (f"; il giorno più difficile è {giorno_art(p['giorno_critico'][0])}." if p['giorno_critico'] else "."))
         if fer["picco"] else "Non ci sono ancora abbastanza dati per indicarlo."),
        (f"Quanti posti ha il parcheggio {nome} di {c}?",
         f"Il parcheggio {nome} ha {num(p['totali'])} posti auto secondo i dati ufficiali."),
        *([(f"Dove si trova il parcheggio {nome} e quando è aperto?",
            f"Il parcheggio {nome} si trova in {DETTAGLI[(c, p['nome'])]['indirizzo']}"
            + (", aperto 24 ore su 24." if DETTAGLI[(c, p['nome'])].get('orario', '').replace(' ', '') == '24/24h'
               else (f"; orario: {DETTAGLI[(c, p['nome'])]['orario']}." if DETTAGLI[(c, p['nome'])].get('orario') else ".")))]
          if DETTAGLI.get((c, p["nome"]), {}).get("indirizzo") else []),
        (f"Come vedere quanti posti liberi ci sono adesso al parcheggio {nome}?",
         f"Questa pagina mostra i posti liberi in tempo reale, presi dalle fonti ufficiali. "
         f"Nella pagina Parcheggi {c} di ParkPulse trovi tutti i parcheggi della città ordinati per posti liberi o per distanza."),
    ]
    faq_html = "".join(f"<details><summary>{e(q)}</summary><p>{e(a)}</p></details>" for q, a in faq)

    pannello = pannello_oggi("Com'è di solito, ora per ora", "il parcheggio " + nome,
                             {"f": p["profilo_f"], "we": p["profilo_we"]}, p["rilevazioni"], p["giorni"],
                             'data-grafico-parcheggio="' + e(p["nome"]) + '"')
    corpo = f"""
<div class="crumbs"><a href="/">ParkPulse</a> › <a href="/{CITTA[c]['slug']}/">Parcheggi {c}</a> › {e(nome)}</div>
<h1>Parcheggio {e(nome)}, {c}</h1>
<p class="lead">{num(p['totali'])} posti · posti liberi in tempo reale e orari migliori, dai dati ufficiali di {e(CITTA[c]['fonte'])}.</p>
<div id="live-park" class="live-park" aria-live="polite"><span class="skeleton">Carico i posti liberi in tempo reale…</span></div>
<div class="cta-row">{naviga}<a class="cta sec" href="/{CITTA[c]['slug']}/">Tutti i parcheggi di {c}</a></div>
{pannello}

<h2>Quando conviene andare</h2>
<div class="kpis">
  <div class="kpi"><div class="v {cls}">{(p['media_feriale'] or 0):.0f}%</div><div class="l">occupazione media nei feriali (8–21)</div></div>
  <div class="kpi"><div class="v">{ora(fer['picco'][0]) if fer['picco'] else '—'}</div><div class="l">ora di punta nei feriali</div></div>
  <div class="kpi"><div class="v">{ora(fer['minimo'][0]) if fer['minimo'] else '—'}</div><div class="l">ora più tranquilla (8–21)</div></div>
  <div class="kpi"><div class="v">{p['pct_pieno']:.0f}%</div><div class="l">rilevazioni con parcheggio pieno</div></div>
</div>
<div class="box" style="margin-top:.8rem">{''.join(f'<p>{x}</p>' for x in frasi_parcheggio(p))}
<p class="note">Calcolato su {num(p['rilevazioni'])} rilevazioni negli ultimi {p['giorni']} giorni · aggiornato il {oggi.strftime('%d/%m/%Y')}</p></div>
{box_alternative(p, vicini)}

{sezione_orari(p)}

{info_html}

<h2>Domande frequenti</h2>
<div class="faq">{faq_html}</div>

{'<h2>Parcheggi vicini a ' + e(nome) + '</h2><p class="note" style="margin-bottom:.6rem">Occupazione media nei feriali (8–21) e distanza in linea d’aria</p><div class="list">' + altri + '</div>' if altri else ''}
<p style="margin-top:1rem"><a href="/osservatorio/#{CITTA[c]['slug']}">Classifica dei parcheggi di {c} →</a></p>
{box_sostegno()}
"""
    jsonld = [
        {"@context": "https://schema.org", "@type": "ParkingFacility", "name": f"Parcheggio {nome}",
         "url": url, "description": descr,
         "containedInPlace": {"@type": "City", "name": c},
         "address": {"@type": "PostalAddress", "addressLocality": c, "addressCountry": "IT"},
         **({"geo": {"@type": "GeoCoordinates", "latitude": p["lat"], "longitude": p["lon"]}} if p["lat"] else {}),
         "amenityFeature": {"@type": "LocationFeatureSpecification", "name": "Posti auto", "value": p["totali"]},
         **info_ld},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "ParkPulse", "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": f"Parcheggi {c}", "item": f"{SITE}/{CITTA[c]['slug']}/"},
            {"@type": "ListItem", "position": 3, "name": f"Parcheggio {nome}", "item": url}]},
        {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]},
        {"@context": "https://schema.org", "@type": "WebPage", "url": url, "name": titolo, "inLanguage": "it",
         "dateModified": oggi.isoformat(), "publisher": {"@id": SITE + "/#org"},
         "isPartOf": {"@type": "WebSite", "url": SITE + "/", "name": "ParkPulse"}},
    ]
    attrs = f'data-page="parcheggio" data-citta="{e(c)}" data-nome="{e(p["nome"])}"'
    return pagina(titolo, descr, url, corpo, jsonld, attrs, attiva=c, stretta=True)


def indice_citta(lista):
    """Indice di saturazione: occupazione media feriale 8–21 pesata sulla capacità."""
    v = [(p["media_feriale"], p["totali"]) for p in lista if p["media_feriale"] is not None]
    if not v:
        return None
    return sum(o * t for o, t in v) / sum(t for _, t in v)


def profilo_citta(cat):
    """Occupazione tipica per ora della città, pesata sui posti di ogni parcheggio."""
    out = {}
    for k in ("f", "we"):
        prof = []
        for h in range(24):
            v = [(x[k][h], x["posti"]) for x in cat if x.get(k) and x[k][h] is not None]
            prof.append(round(sum(o * t for o, t in v) / sum(t for _, t in v), 1) if v else None)
        out[k] = prof
    return out


def estremi(prof, ore=ORE_GIORNO):
    v = [(h, prof[h]) for h in ore if prof and prof[h] is not None]
    if not v:
        return None, None
    return max(v, key=lambda x: x[1]), min(v, key=lambda x: x[1])


def frase_giornata(soggetto, prof):
    """'Nei feriali X è più pieno verso le 11 (53%) e più libero verso le 20 (22%).' — dati reali, nessuna stima."""
    parti = []
    for k, quando in (("f", "Nei giorni feriali"), ("we", "Nel weekend")):
        mx, mn = estremi(prof.get(k))
        if mx and mn:
            parti.append(f"{quando} {soggetto} è più pieno verso le <strong>{ora(mx[0])}</strong> ({mx[1]:.0f}%) "
                         f"e più libero verso le <strong>{ora(mn[0])}</strong> ({mn[1]:.0f}%).")
    return " ".join(parti)


def pannello_oggi(titolo, soggetto, prof, n_ril, giorni, attrs):
    """Grafico 'com'è di solito a quest'ora' (disegnato da app.js) con testo statico per chi non ha JS e per i motori."""
    return f"""
<section class="oggi" {attrs}>
  <div class="oggi-head">
    <h2>{titolo}</h2>
    <div class="seg seg-giorno" role="group" aria-label="Tipo di giorno">
      <button type="button" data-giorno="f" aria-pressed="true">Feriali</button>
      <button type="button" data-giorno="we" aria-pressed="false">Weekend</button>
    </div>
  </div>
  <div class="fatti" aria-live="polite"></div>
  <div class="grafico" role="img" aria-label="Grafico dell'occupazione tipica per ora — {e(soggetto)}"></div>
  <p class="oggi-testo">{frase_giornata(soggetto, prof)}</p>
  <p class="note">Linea: media storica su {num(n_ril)} rilevazioni ufficiali in {giorni} giorni. Punto: ultimo dato.</p>
</section>"""


def media_pesata_capienza(lista, *chiavi):
    v = [(p["profili"][k]["media"], p["totali"]) for p in lista for k in chiavi if p["profili"][k]["media"] is not None]
    if not v:
        return None
    return sum(o * t for o, t in v) / sum(t for _, t in v)


def ora_critica_citta(lista):
    best = None
    for d in FERIALI + [6, 0]:
        for h in ORE_GIORNO:
            vals = [(p["grid"][(d, h)]["occ"], p["totali"]) for p in lista
                    if (d, h) in p["grid"] and p["grid"][(d, h)]["n"] >= MIN_N_CRITICO]
            # Serve la maggior parte dei parcheggi (≥ 2/3): con pochi dati un solo parcheggio
            # pieno faceva risultare «critica» tutta la città (es. Bologna martedì 15:00 al 95%).
            if len(vals) < max(1, -(-2 * len(lista) // 3)):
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
            f"<td class='n opz'>{num(p['totali'])}</td>"
            f"<td class='n'><span class='pill {cls}'>{(p['media_feriale'] or 0):.0f}%</span></td>"
            f"<td class='n'>{ora(fer['picco'][0]) if fer['picco'] else '—'}</td>"
            f"<td class='n opz'>{p['pct_pieno']:.0f}%</td>"
            f"<td>{fasce(p['consigliati']) or '<span class=note>spesso pieno</span>'}</td></tr>")
    return f"""<div class="rank-wrap"><table class="rank">
<thead><tr><th>#</th><th>Parcheggio</th><th class="opz">Posti</th><th>Occ. media</th><th>Punta</th><th class="opz">Pieno</th><th>Quando andare (feriali)</th></tr></thead>
<tbody>{''.join(righe)}</tbody></table></div>"""


# ─── Rapporti dell'Osservatorio (un weekend a confronto con il solito) ──────────
# Dati calcolati da strumenti/rapporto_weekend.py e salvati in data/rapporti/AAAA-MM-GG.json (sabato).
RAPPORTI = []   # [{"url", "titolo", "sabato", "dati"}], dal più recente
MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
        "ottobre", "novembre", "dicembre"]


def _media_ore(prof, ore):
    v = [prof[str(h)] for h in ore if str(h) in prof]
    return sum(v) / len(v) if v else None


def carica_rapporti(out):
    cartella = os.path.join(out, "data", "rapporti")
    if not os.path.isdir(cartella):
        return
    for fn in sorted(os.listdir(cartella), reverse=True):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(cartella, fn), encoding="utf-8") as f:
            d = json.load(f)
        sab = datetime.strptime(d["sabato"], "%Y-%m-%d").date()
        dom = sab + timedelta(days=1)
        periodo = (f"{sab.day}-{dom.day} {MESI[dom.month - 1]} {dom.year}" if sab.month == dom.month
                   else f"{sab.day} {MESI[sab.month - 1]} - {dom.day} {MESI[dom.month - 1]} {dom.year}")
        RAPPORTI.append({"url": f"/osservatorio/weekend-{slugify(periodo)}/", "periodo": periodo,
                         "titolo": f"Parcheggi nel weekend del {periodo}: quanto erano pieni", "sabato": sab,
                         "file": f"/data/rapporti/{fn}", "dati": d})


def genera_rapporto(r, slugs):
    d, sab = r["dati"], r["sabato"]
    gsab, gdom = f"sabato {sab.day} {MESI[sab.month - 1]}", f"Domenica {(sab + timedelta(days=1)).day}"
    sezioni, sintesi, faq = [], [], []
    for c, x in d["citta"].items():
        pom = _media_ore(x["sabato"], range(15, 19))
        pom_dom = _media_ore(x["domenica"], range(15, 19))
        norm = _media_ore(x["sabato_normale"], range(15, 19)) if x["sabati_normali_usati"] >= 4 else None
        fer = _media_ore(x["feriale"], range(15, 19))
        pk = x["parcheggi_dettaglio"]
        pieni = sorted([p for p in pk if p["pieno_da"] is not None and p["pieno_da"] <= 18], key=lambda p: p["pieno_da"])
        liberi = sorted([p for p in pk if p["occ_15_19"] < 85 and p not in pieni], key=lambda p: p["occ_15_19"])[:3]

        def link(p):
            nome = nome_leggibile(p["nome"])
            sl = slug_parcheggio(c, p["nome"])
            return f'<a href="/parcheggi/{sl}">{e(nome)}</a>' if sl in slugs else e(nome)

        confronto = (f", contro il <strong>{norm:.0f}%</strong> di un sabato normale" if norm is not None
                     else f", contro il <strong>{fer:.0f}%</strong> di un pomeriggio feriale della stessa settimana"
                     if fer is not None else "")
        frasi = [f"{gsab[0].upper() + gsab[1:]}, tra le 15 e le 19, i {x['parcheggi']} parcheggi monitorati erano pieni in media al "
                 f"<strong>{pom:.0f}%</strong>{confronto}."]
        if x["ore_sopra_90"]:
            frasi.append(f"Sopra il 90% dalle {ora(x['ore_sopra_90'][0])} alle {ora(x['ore_sopra_90'][-1] + 1)}.")
        if pieni:
            frasi.append(f"<strong>{len(pieni)} {'parcheggio pieno' if len(pieni) == 1 else 'parcheggi pieni'}</strong> "
                         f"(oltre il 95%) già durante il giorno: "
                         + (elenco_naturale(f"{link(p)} dalle {ora(p['pieno_da'])}" for p in pieni) if len(pieni) <= 7
                            else ", ".join(f"{link(p)} dalle {ora(p['pieno_da'])}" for p in pieni[:6])
                            + f" e altri {len(pieni) - 6}") + ".")
        if liberi:
            frasi.append("Dove c'era più posto nel pomeriggio: "
                         + elenco_naturale(f"{link(p)} ({p['occ_15_19']:.0f}%)" for p in liberi) + ".")
        if pom_dom is not None:
            frasi.append(f"{gdom}, stessa fascia oraria: {pom_dom:.0f}%.")
        ore = [10, 12, 14, 16, 18, 20]
        cols = [("Sab", x["sabato"]), ("Dom", x["domenica"])] + (
            [("Sabato normale", x["sabato_normale"])] if norm is not None else [("Feriale", x["feriale"])])
        tab = ("<div class='rank-wrap'><table class='rank'><thead><tr><th>Ora</th>"
               + "".join(f"<th>{t}</th>" for t, _ in cols) + "</tr></thead><tbody>"
               + "".join("<tr><td>" + ora(h) + "</td>" + "".join(
                   f"<td class='n'>{v[str(h)]:.0f}%</td>" if str(h) in v else "<td class='n'>—</td>" for _, v in cols)
                   + "</tr>" for h in ore) + "</tbody></table></div>")
        sezioni.append(f'<h2 id="{CITTA[c]["slug"]}">{c}</h2><ul class="punti">'
                       + "".join(f"<li>{f}</li>" for f in frasi) + f"</ul>{tab}"
                       + f'<p class="note">Occupazione media pesata sui posti. Fonte: {e(CITTA[c]["fonte"])}. '
                       f'<a href="/{CITTA[c]["slug"]}/shopping/">Dove parcheggiare a {c} il sabato</a> · '
                       f'<a href="/{CITTA[c]["slug"]}/">posti liberi adesso</a>.</p>')
        sintesi.append(f"<div><b>{pom:.0f}%</b><span>{c}, sabato 15–19</span></div>")
        faq.append((f"Quanto erano pieni i parcheggi di {c} {gsab}?",
                    re.sub(r"<[^>]+>", "", " ".join(frasi[:3]))))
    titolo = f"{r['titolo']} | Osservatorio ParkPulse"
    descr = ("Bologna, Torino e Firenze: occupazione dei parcheggi ora per ora nel weekend del "
             f"{r['periodo']}, parcheggi pieni e dove c'era posto, a confronto con un weekend normale.")
    n_norm = max(x["sabati_normali_usati"] for x in d["citta"].values())
    corpo = f"""
<div class="crumbs"><a href="/">ParkPulse</a> › <a href="/osservatorio/">Osservatorio</a> › Weekend del {r['periodo']}</div>
<span class="tag">Rapporto · dati ufficiali</span>
<h1>{e(r['titolo'])}</h1>
<p class="lead">Com'è andato il weekend nei parcheggi in struttura di {elenco_naturale(d['citta'])}:
96 rilevazioni al giorno per città (una ogni 15 minuti), confrontate con i sabati normali.</p>
<div class="kpis">{''.join(sintesi)}</div>
{''.join(sezioni)}
<h2>Metodo e uso dei dati</h2>
<div class="box">
<p>Occupazione = posti occupati / posti totali, dai dati open data ufficiali, media per ora (ora italiana) pesata
sul numero di posti di ogni parcheggio. «Pieno» = oltre il 95% dei posti occupati.
«Sabato normale» = media dei {n_norm} sabati precedenti al mese del rapporto (fino a 120 giorni prima), quando
disponibili; prima dell'8 dicembre 2026 le rilevazioni erano meno frequenti, quindi il confronto è indicativo.
Per Firenze il confronto è con i pomeriggi feriali della stessa settimana (dati ripresi l'8 dicembre).</p>
<p>Dati del rapporto: <a href="{r['file']}">{r['file'].rsplit('/', 1)[-1]}</a> (CC BY 4.0).
Citazione suggerita: <em>“Fonte: Osservatorio ParkPulse (parkpulse.it) su dati open data ufficiali”</em>.
Per giornalisti: <a href="mailto:{EMAIL}?subject=Rapporto%20ParkPulse">{EMAIL}</a>.</p>
</div>
{box_sostegno()}
"""
    url = SITE + r["url"]
    jsonld = [
        {"@context": "https://schema.org", "@type": "Article", "headline": r["titolo"], "description": descr,
         "url": url, "inLanguage": "it", "datePublished": d["generato"][:10], "dateModified": d["generato"][:10],
         "author": {"@id": SITE + "/#org"}, "publisher": {"@id": SITE + "/#org"},
         "about": [{"@type": "City", "name": c} for c in d["citta"]]},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "ParkPulse", "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": "Osservatorio", "item": SITE + "/osservatorio/"},
            {"@type": "ListItem", "position": 3, "name": f"Weekend del {r['periodo']}", "item": url}]},
        {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]},
    ]
    return pagina(titolo, descr, url, corpo, jsonld, 'data-page="rapporto"', attiva="Osservatorio", stretta=True)


def sezione_rapporti():
    if not RAPPORTI:
        return ""
    return ('<h2 id="rapporti">Rapporti</h2><ul class="punti">'
            + "".join(f'<li><a href="{r["url"]}">{e(r["titolo"])}</a></li>' for r in RAPPORTI[:12]) + "</ul>")


def genera_osservatorio(parcheggi, tot, oggi, catalogo):
    per_citta = {c: [p for p in parcheggi if p["citta"] == c] for c in CITTA}
    sezioni, riassunto = [], []
    for c, lista in per_citta.items():
        if not lista and catalogo.get(c) and c not in FONTI_FERME:
            # Dati appena ripresi (o parcheggi nuovi): conteggio dichiarato, statistiche non ancora calcolabili
            sezioni.append(f'<h2 id="{CITTA[c]["slug"]}">{c}</h2><p>A {c} ParkPulse monitora '
                           f'<strong>{len(catalogo[c])} parcheggi</strong> in tempo reale. Le statistiche (ore di punta, '
                           f'giorni migliori) compariranno qui quando lo storico avrà almeno {MIN_GIORNI} giorni e '
                           f'{MIN_RILEVAZIONI} rilevazioni per parcheggio. Intanto: '
                           f'<a href="/{CITTA[c]["slug"]}/">posti liberi adesso a {c}</a>.</p>')
            continue
        if not lista:
            if c in FONTI_FERME:
                sezioni.append(f'<h2 id="{CITTA[c]["slug"]}">{c}</h2><p class="avviso">La fonte ufficiale '
                               f'({e(CITTA[c]["fonte"])}) ripete da settimane gli stessi valori: i dati di {c} sono '
                               f'esclusi finché non riprenderà ad aggiornarsi.</p>')
            continue
        idx = indice_citta(lista)
        crit = ora_critica_citta(lista)
        top = lista[0]
        posti = sum(p["totali"] for p in lista)
        cls, _ = livello(idx)
        n_mon = len(catalogo.get(c, []))
        conteggio = (f"{n_mon} parcheggi" if n_mon == len(lista)
                     else f"{len(lista)} dei {n_mon} parcheggi monitorati")
        nota_conteggio = ("" if n_mon == len(lista) else
                          (" L'altro ha" if n_mon - len(lista) == 1 else f" Gli altri {n_mon - len(lista)} hanno")
                          + " ancora troppo poche rilevazioni per statistiche affidabili.")
        riassunto.append(f"""<div class="kpi"><div class="l">{c}</div>
<div class="v {cls}">{idx:.0f}%</div><div class="l">indice di saturazione · {conteggio}</div></div>""")
        testo_curve = frase_giornata("l'insieme dei parcheggi di " + c, profilo_citta(
            [{"f": p["profilo_f"], "we": p["profilo_we"], "posti": p["totali"]} for p in lista]))
        crit_txt = (f"Il momento più critico in città è <strong>{giorno_art(crit[0])} alle {ora(crit[1])}</strong> "
                    f"({crit[2]:.0f}% di occupazione media pesata). ") if crit else ""
        sezioni.append(f"""
<h2 id="{CITTA[c]['slug']}">{c}</h2>
<p>A {c} ParkPulse analizza <strong>{conteggio}</strong> per <strong>{num(posti)} posti</strong>.{nota_conteggio}
L'indice di saturazione nei giorni feriali è {del_(idx, True)}. {crit_txt}
Il parcheggio più sotto pressione è <a href="/parcheggi/{top['slug']}">{e(top['nome_leggibile'])}</a>
({(top['media_feriale'] or 0):.0f}% di occupazione media, pieno nel {top['pct_pieno']:.0f}% delle rilevazioni).</p>
<div class="confronto" data-confronto-citta="{c}"><div class="grafico" role="img" aria-label="Occupazione tipica per ora a {c}: feriali e weekend"></div>
<div class="legenda"><span class="sw s1"></span>Feriali <span class="sw s2"></span>Weekend</div>
<p class="oggi-testo">{testo_curve}</p></div>
<div style="margin-top:.8rem">{tabella_classifica(lista)}</div>
<p class="note" style="margin-top:.4rem">Fonte: {e(CITTA[c]['fonte'])}. <a href="/{CITTA[c]['slug']}/">Posti liberi adesso a {c} →</a></p>""")

    dal = str(tot.get("primo") or "")[:10]
    dal_txt = datetime.strptime(dal, "%Y-%m-%d").strftime("%d/%m/%Y") if dal else "—"
    titolo = "Osservatorio parcheggi: occupazione e classifiche | ParkPulse"
    descr = ("Quanto sono pieni i parcheggi di Bologna, Torino e Firenze? Indice di saturazione, "
             "classifiche, ore di punta e orari migliori calcolati su dati ufficiali. Open data CC BY 4.0.")
    corpo = f"""
<span class="tag">Osservatorio · aggiornato il {oggi.strftime('%d/%m/%Y')}</span>
<h1>Osservatorio ParkPulse sui parcheggi urbani</h1>
<p class="lead">Quanto sono pieni i parcheggi in struttura di Bologna, Torino e Firenze, a che ora e in quali giorni.
Statistiche indipendenti calcolate su <strong>{num(tot['n'])} rilevazioni</strong> raccolte dal {dal_txt}
dalle fonti open data ufficiali, aggiornate ogni giorno.</p>
<div class="kpis">{''.join(riassunto)}</div>
<p class="note" style="margin-top:.5rem">Indice di saturazione = occupazione media nei giorni feriali tra le 8 e le 21,
pesata sul numero di posti di ciascun parcheggio. Ultimi {GIORNI_FINESTRA} giorni.</p>
{sezione_rapporti()}
{''.join(sezioni)}

<h2 id="metodo">Metodologia</h2>
<div class="box">
<p>ParkPulse interroga regolarmente le API open data ufficiali e registra posti liberi e posti totali
di ciascun parcheggio. L'<strong>occupazione</strong> è 1 − posti liberi / posti totali. Le medie per giorno e ora sono
calcolate sugli ultimi {GIORNI_FINESTRA} giorni, in ora italiana; una media è mostrata solo se si basa su almeno
{MIN_N_ORA} rilevazioni. Un parcheggio è considerato <strong>pieno</strong> quando ha il 5% o meno di posti liberi.
Sono esclusi i parcheggi con meno di {MIN_RILEVAZIONI} rilevazioni o senza dati negli ultimi {ATTIVO_ENTRO_GIORNI} giorni
e le rilevazioni incoerenti (posti liberi negativi o superiori al totale).</p>
<p>Per Firenze l'API non fornisce la capacità: usiamo la capienza dichiarata dal gestore; i parcheggi con capienza
non nota non sono inclusi. Eventi, chiusure e guasti dei sensori possono influire sui dati.</p>
</div>

<h2 id="dati">Dati aperti e come citarci</h2>
<div class="box">
<p>I dati aggregati sono liberamente riutilizzabili con licenza
<a href="https://creativecommons.org/licenses/by/4.0/deed.it">CC BY 4.0</a>:
<a href="/data/parkpulse-stats.json">parkpulse-stats.json</a> ·
<a href="/data/parkpulse-orari.csv">parkpulse-orari.csv</a> (occupazione media giorno × ora per parcheggio).</p>
<p>Per esplorare lo storico con grafici e filtri c'è la <a href="{ANALISI}" data-ev="dashboard_click">dashboard di analisi</a>
(ospitata su Streamlit: se non è stata usata di recente si avvia in circa 30 secondi).</p>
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
        **({"temporalCoverage": f"{dal}/{oggi.isoformat()}"} if dal else {}),
        "spatialCoverage": [{"@type": "Place", "name": c} for c in CITTA],
        "creator": {"@type": "Organization", "@id": SITE + "/#org", "name": "ParkPulse", "url": SITE},
        "isBasedOn": [CITTA[c]["fonte_url"] for c in CITTA],
        "variableMeasured": ["occupazione media (%) per giorno e ora", "posti totali", "percentuale di rilevazioni con parcheggio pieno"],
        "dateModified": oggi.isoformat(),
        "distribution": [
            {"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": f"{SITE}/data/parkpulse-stats.json"},
            {"@type": "DataDownload", "encodingFormat": "text/csv", "contentUrl": f"{SITE}/data/parkpulse-orari.csv"}],
    }]
    return pagina(titolo, descr, f"{SITE}/osservatorio/", corpo, jsonld, 'data-page="osservatorio"',
                  attiva="Osservatorio", stretta=True)


def genera_citta(c, stats, catalogo_c, oggi, anagrafica=()):
    slug = CITTA[c]["slug"]
    url = f"{SITE}/{slug}/"
    n_cat = len(catalogo_c)
    posti = sum(v["posti"] for v in catalogo_c)
    sosp = sospesa(c, catalogo_c)
    quando = NOTE_SOSPENSIONE.get(c, "da alcune settimane")
    if sosp:
        n_an = len(anagrafica)
        titolo = (f"Parcheggi {c}: i {n_an} parcheggi in struttura, mappa e indicazioni | ParkPulse" if n_an
                  else f"Parcheggi {c}: dati in tempo reale sospesi | ParkPulse")
        descr = ((f"I {n_an} parcheggi in struttura di {c} con posizione, capienza e navigazione. "
                  if n_an else "")
                 + f"Posti liberi in tempo reale sospesi: la fonte open data ufficiale non si aggiorna {quando}.")
    else:
        titolo = f"Parcheggi {c} liberi adesso: {n_cat} in tempo reale | ParkPulse"
        descr = (f"Posti liberi adesso nei {n_cat} parcheggi di {c} ({num(posti)} posti), dai dati ufficiali: "
                 "ordinati per disponibilità o distanza, con orari migliori. Gratis.")

    # Lista iniziale (visibile anche senza JavaScript e ai motori di ricerca); app.js la sostituisce con i dati live
    if catalogo_c:
        def meta_statica(v):
            parti = [f"{num(v['posti'])} posti"]
            if v.get("media") is not None:
                parti.append(f"di solito {v['media']}% occupato nei feriali")
            if v.get("punta") is not None:
                parti.append(f"punta alle {ora(v['punta'])}")
            return " · ".join(parti)
        iniziale = "".join(
            f'<article class="park"><div class="park-main"><h3>'
            + (f'<a href="/parcheggi/{v["slug"]}">{e(v["nome_leggibile"])}</a>' if v["slug"] else e(v["nome_leggibile"]))
            + f'</h3><div class="park-meta">{meta_statica(v)}</div><div class="bar" aria-hidden="true"><span></span></div></div>'
              f'<div class="park-side"><div class="free skeleton">…<small>liberi</small></div></div></article>'
            for v in catalogo_c)
    else:
        iniziale = '<p class="skeleton">Carico i posti liberi in tempo reale…</p>'

    seo = ""
    if stats:
        idx = indice_citta(stats)
        crit = ora_critica_citta(stats)
        piu_pieni = elenco_naturale([f'<a href="/parcheggi/{p["slug"]}">{e(p["nome_leggibile"])}</a>' for p in stats[:3]])
        piu_liberi = elenco_naturale([f'<a href="/parcheggi/{p["slug"]}">{e(p["nome_leggibile"])}</a>' for p in stats[-3:][::-1]])
        grande = max(catalogo_c, key=lambda v: v["posti"])
        we = media_pesata_capienza(stats, "sabato", "domenica")
        mai_pieni = sum(1 for p in stats if p["pct_pieno"] < 1)
        righe_num = [
            ("Parcheggi monitorati", f"{n_cat}"),
            ("Posti auto in totale", num(posti)),
            ("Parcheggio più grande", f"{e(grande['nome_leggibile'])} ({num(grande['posti'])} posti)"),
            ("Occupazione media nei feriali, 8–21", f"{idx:.0f}%"),
        ]
        if we is not None:
            righe_num.append(("Occupazione media nel weekend, 8–21", f"{we:.0f}%"))
        if crit:
            righe_num.append(("Momento più difficile", f"{GIORNI[crit[0]].lower()} verso le {ora(crit[1])}"))
        righe_num.append(("Parcheggi quasi mai pieni", f"{mai_pieni} su {len(stats)}"))
        frase_we = ""
        if we is not None:
            frase_we = (f"Nel weekend l'occupazione media "
                        f"{'scende ' + al(we, True) if we < idx else 'è ' + del_(we, True)}.")
        tabella = "".join(f"<tr><th scope='row'>{a}</th><td>{b}</td></tr>" for a, b in righe_num)
        seo = f"""
<h2>Quando è più facile trovare parcheggio a {c}</h2>
<div class="box">
<p>Nei giorni feriali, tra le 8 e le 21, i parcheggi in struttura di {c} sono occupati in media {al(idx, True)}.{f' Il momento più difficile è <strong>{giorno_art(crit[0])} verso le {ora(crit[1])}</strong> ({crit[2]:.0f}%).' if crit else ''}
{frase_we}</p>
<p>I parcheggi più sotto pressione sono {piu_pieni}; quelli dove di solito è più facile trovare posto sono {piu_liberi}.
Ogni parcheggio ha una pagina con ora di punta, orari consigliati e occupazione per giorno e ora.</p>
</div>
<h3>{c} in numeri</h3>
<table class="numeri"><tbody>{tabella}</tbody></table>
<p class="note">Statistiche su {num(sum(p['rilevazioni'] for p in stats))} rilevazioni degli ultimi {GIORNI_FINESTRA} giorni,
aggiornate il {oggi.strftime('%d/%m/%Y')}. Fonte: <a href="{CITTA[c]['fonte_url']}">{e(CITTA[c]['fonte'])}</a>.
<a href="/osservatorio/#{slug}">Classifica completa nell'Osservatorio →</a></p>"""

    elenco_sosp = ""
    nomi_anag = sorted({nome_leggibile(r["nome"]) for r in anagrafica})
    if sosp and anagrafica:
        righe_a = []
        for r in sorted(anagrafica, key=lambda r: nome_leggibile(r["nome"])):
            nav = (f'<a class="go" href="https://www.google.com/maps/dir/?api=1&destination={r["lat"]},{r["lon"]}'
                   f'&travelmode=driving" data-ev="naviga_maps">Vai ›</a>') if r.get("lat") and r.get("lon") else ""
            posti_txt = f"{num(r['totali'])} posti (capienza dichiarata dal gestore)" if r.get("totali") else ""
            geo_attr = (f' data-lat="{r["lat"]}" data-lon="{r["lon"]}" data-posti="{int(r.get("totali") or 0)}"'
                        if r.get("lat") and r.get("lon") else "")
            righe_a.append(f'<article class="anag park"{geo_attr} data-nome="{e(nome_leggibile(r["nome"]))}">'
                           f'<div class="park-main"><h3>{e(nome_leggibile(r["nome"]))}</h3>'
                           f'<div class="park-meta">{posti_txt}</div></div><div class="park-side">{nav}</div></article>')
        tot_posti = sum(int(r.get("totali") or 0) for r in anagrafica)
        elenco_sosp = f"""
<h2>I {len(anagrafica)} parcheggi di {c} che monitoriamo</h2>
<p class="sotto-h">Nomi e posizioni arrivano dall'anagrafica della fonte ufficiale; in tutto {num(tot_posti)} posti.
Puoi usare «Vai» per la navigazione, ma la disponibilità in tempo reale tornerà solo quando la fonte riprenderà.</p>
<div class="toolbar"><button id="btn-mappa" class="chip" type="button" aria-expanded="false" aria-controls="box-mappa">Mappa</button></div>
<div class="live-grid">
  <div class="park-list">{''.join(righe_a)}</div>
  <aside id="box-mappa" class="box-mappa"><div id="mappa" class="mappa" role="region" aria-label="Mappa dei parcheggi di {c}"></div>
  <p class="note legenda-mappa">Posizioni dall'anagrafica ufficiale · posti liberi non disponibili</p></aside>
</div>
<h2>Cosa troverai qui quando i dati torneranno</h2>
<div class="box"><p>Per ogni parcheggio di {c}: posti liberi aggiornati, confronto con «di solito a quest'ora»,
ora di punta e orari consigliati calcolati sullo storico, come già succede per
{' e '.join(f'<a href="/{CITTA[x]["slug"]}/">{x}</a>' for x in CITTA if x != c)}.
Le statistiche storiche di {c} non sono pubblicate perché i valori raccolti dopo il blocco della fonte erano copie
dello stesso dato: li abbiamo cancellati per non falsare le medie.</p></div>"""
    faq = [
        (f"Quali parcheggi di {c} monitora ParkPulse?",
         (f"I parcheggi in struttura presenti nella fonte open data ufficiale: {', '.join(nomi_anag)}."
          if nomi_anag else f"I parcheggi in struttura presenti nella fonte open data ufficiale ({CITTA[c]['fonte']}).")),
        (f"Da quando i dati dei parcheggi di {c} sono sospesi?",
         f"La fonte ufficiale ({CITTA[c]['fonte']}) ripete sempre gli stessi valori {quando}. ParkPulse controlla "
         "a ogni aggiornamento la data dell'ultimo dato pubblicato e scarta quelli fermi da più di 6 ore."),
        (f"Perché non ci sono statistiche storiche per {c}?",
         "Le rilevazioni salvate dopo il blocco della fonte erano copie dello stesso valore, quindi non descrivevano "
         "la realtà: le abbiamo cancellate. Le statistiche ripartiranno con i primi dati reali."),
        (f"Come trovo parcheggio a {c} nel frattempo?",
         "Consulta i pannelli informativi in città e i canali del gestore del parcheggio. Su ParkPulse puoi comunque "
         "aprire la navigazione verso ciascun parcheggio dall'elenco in questa pagina."),
        (f"Perché non vedo i posti liberi di {c}?",
         f"La fonte ufficiale ({CITTA[c]['fonte']}) non pubblica dati aggiornati {quando}: ripete sempre gli stessi "
         "valori. Per non mostrare numeri sbagliati ParkPulse ha sospeso la città; i dati torneranno automaticamente "
         "appena la fonte riprenderà ad aggiornarsi."),
        ("Dove trovo i posti liberi in altre città?",
         "ParkPulse mostra in tempo reale i parcheggi di " + " e ".join(x for x in CITTA if x != c) + "."),
    ] if sosp else [
        (f"Come trovo parcheggio libero a {c} adesso?",
         f"In questa pagina vedi i posti liberi di tutti i parcheggi in struttura di {c}, aggiornati dalle fonti ufficiali "
         f"({CITTA[c]['fonte']}). Tocca «Vicino a me» per ordinarli per distanza e «Vai» per aprire la navigazione."),
        (f"Qual è l'orario migliore per parcheggiare a {c}?",
         (f"In media i parcheggi di {c} sono più pieni nella tarda mattinata dei giorni feriali"
          + (f", con il picco {giorno_art(crit[0])} verso le {ora(crit[1])}" if stats and crit else "")
          + ". La sera e la domenica trovi posto più facilmente. Ogni parcheggio ha la sua pagina con gli orari migliori.")
         if stats else f"Dipende dal parcheggio: in genere la tarda mattinata dei feriali è la fascia più difficile."),
        ("Cosa significa «più libero del solito»?",
         "Confrontiamo l'occupazione attuale con la media dello stesso parcheggio alla stessa ora "
         "(feriali o weekend) calcolata sullo storico ParkPulse."),
        ("ParkPulse è gratuito?",
         "Sì, è gratuito, senza registrazione e senza pubblicità. È un progetto indipendente sostenuto dalle donazioni."),
    ]
    faq_html = "".join(f"<details><summary>{e(q)}</summary><p>{e(a)}</p></details>" for q, a in faq)

    avviso_ferma = ""
    if sosp:
        avviso_ferma = (f'<p class="avviso"><b>Dati di {c} sospesi.</b> La fonte ufficiale '
                        f'(<a href="{CITTA[c]["fonte_url"]}">{e(CITTA[c]["fonte"])}</a>) non si aggiorna {quando} e ripete '
                        f'sempre gli stessi valori. Per non mostrarti numeri sbagliati li abbiamo esclusi: torneranno qui '
                        f'automaticamente appena la fonte riprenderà.</p>')
    pannello = ""
    if not sosp and stats:
        pannello = pannello_oggi(f"Com'è di solito a {c}, ora per ora", f"l'insieme dei parcheggi di {c}",
                                 profilo_citta(catalogo_c), sum(p["rilevazioni"] for p in stats),
                                 max(p["giorni"] for p in stats), f'data-grafico-citta="{c}"')
    toolbar = f"""<div class="toolbar">
  <label class="sr-only" for="cerca">Cerca un parcheggio a {c}</label>
  <input id="cerca" type="search" placeholder="Cerca un parcheggio a {c}" autocomplete="off" enterkeyhint="search">
  <div class="azioni">
    <button id="btn-vicino" class="chip primary" type="button">Vicino a me</button>
    <div class="seg" role="group" aria-label="Ordina">
      <button type="button" data-ordine="liberi" aria-pressed="true">Più posti</button>
      <button type="button" data-ordine="vicino" aria-pressed="false">Più vicini</button>
    </div>
    <button id="btn-mappa" class="chip" type="button" aria-expanded="false" aria-controls="box-mappa">Mappa</button>
  </div>
</div>"""
    mappa = f"""<aside id="box-mappa" class="box-mappa"><div id="mappa" class="mappa" role="region" aria-label="Mappa dei parcheggi di {c}"></div>
  <p class="note legenda-mappa"><span class="facile">●</span> libero · <span class="medio">●</span> quasi pieno · <span class="difficile">●</span> pieno</p></aside>"""
    corpo = f"""
<div class="live-head">
  <h1>{'Parcheggi a ' + c if sosp else 'Parcheggi liberi a ' + c}</h1>
  <p id="stato" class="stato" aria-live="polite"><span class="dot off"></span>{'Dati in tempo reale sospesi' if sosp else 'Carico i dati in tempo reale…'}</p>
</div>
{'<div id="sommario" class="sommario"></div>' if sosp else '<div id="sommario" class="sommario">' + ''.join(f'<div class="stat"><div class="v">—</div><div class="l">{x}</div></div>' for x in ('posti liberi', 'occupazione', 'parcheggi')) + '<p class="sommario-nota neutra">Confronto con il solito in caricamento…</p></div>'}
{avviso_ferma}
<p id="avviso" class="avviso" hidden></p>
{link_shopping(c, oggi) if not sosp else ''}
{pannello}
{'' if sosp else toolbar}
<div class="live-grid">
  <div id="lista" class="park-list">{'' if sosp else iniziale}</div>
  {'' if sosp else mappa}
</div>
<noscript><p class="avviso">Attiva JavaScript per vedere i posti liberi in tempo reale.</p></noscript>
{elenco_sosp}
{seo}
<h2>Domande frequenti</h2>
<div class="faq">{faq_html}</div>
<p class="altre-citta">Altre città: {' · '.join(f'<a href="/{CITTA[x]["slug"]}/">Parcheggi {x}</a>' for x in CITTA if x != c)}</p>
{box_sostegno()}
"""
    jsonld = [
        {"@context": "https://schema.org", "@type": "CollectionPage", "name": titolo, "description": descr, "url": url,
         "inLanguage": "it", "about": {"@type": "City", "name": c}, "dateModified": oggi.isoformat(),
         "publisher": {"@id": SITE + "/#org"},
         "isBasedOn": CITTA[c]["fonte_url"],
         **({"mainEntity": {"@type": "ItemList", "name": f"Parcheggi in struttura a {c}", "numberOfItems": n_cat,
             "itemListElement": [
                 {"@type": "ListItem", "position": i, "item": {
                     "@type": "ParkingFacility", "name": f"Parcheggio {v['nome_leggibile']}",
                     **({"url": f"{SITE}/parcheggi/{v['slug']}"} if v["slug"] else {}),
                     "address": {"@type": "PostalAddress", "addressLocality": c, "addressCountry": "IT"},
                     **({"geo": {"@type": "GeoCoordinates", "latitude": v["lat"], "longitude": v["lon"]}}
                        if v.get("lat") and v.get("lon") else {}),
                     "amenityFeature": {"@type": "LocationFeatureSpecification", "name": "Posti auto", "value": v["posti"]}}}
                 for i, v in enumerate(catalogo_c, 1)]}} if catalogo_c and not sosp else {}),
         **({"mainEntity": {"@type": "ItemList", "name": f"Parcheggi in struttura a {c}", "numberOfItems": len(anagrafica),
             "itemListElement": [
                 {"@type": "ListItem", "position": i, "item": {
                     "@type": "ParkingFacility", "name": f"Parcheggio {nome_leggibile(r['nome'])}",
                     "address": {"@type": "PostalAddress", "addressLocality": c, "addressCountry": "IT"},
                     **({"geo": {"@type": "GeoCoordinates", "latitude": r["lat"], "longitude": r["lon"]}}
                        if r.get("lat") and r.get("lon") else {}),
                     **({"amenityFeature": {"@type": "LocationFeatureSpecification", "name": "Posti auto",
                                            "value": int(r["totali"])}} if r.get("totali") else {})}}
                 for i, r in enumerate(sorted(anagrafica, key=lambda r: nome_leggibile(r["nome"])), 1)]}}
            if sosp and anagrafica else {})},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "ParkPulse", "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": f"Parcheggi {c}", "item": url}]},
        {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]},
    ]
    attrs = f'data-page="citta" data-citta="{c}"' + (' data-sospesa="1"' if sosp else "")
    return pagina(titolo, descr, url, corpo, jsonld, attrs, attiva=c)


# ─── Pagine "shopping" per città (/bologna/shopping/): sabato e domenica in centro ─────────
# Titolo e testo seguono la stagione (Natale, saldi, resto dell'anno); i numeri sono solo medie reali
# dello storico del sabato e della domenica. Nessuna data di eventi: non la possiamo verificare ogni anno.
SHOPPING = {}          # citta -> dati calcolati (solo città con dati sufficienti)
ORE_SHOPPING = range(9, 21)
POMERIGGIO = range(15, 19)


def stagione_shopping(oggi):
    m, d = oggi.month, oggi.day
    if (m == 11 and d >= 20) or (m == 12 and d <= 24):
        return {"chiave": "natale", "cosa": "lo shopping di Natale", "breve": "shopping di Natale",
                "titolo": "Parcheggi {c} per lo shopping di Natale {anno}: dove trovare posto"}
    if (m == 12 and d >= 25) or m == 1:
        return {"chiave": "saldi", "cosa": "i saldi invernali", "breve": "saldi invernali",
                "titolo": "Parcheggi {c} per i saldi invernali {anno}: dove trovare posto"}
    if m in (7, 8):
        return {"chiave": "saldi", "cosa": "i saldi estivi", "breve": "saldi estivi",
                "titolo": "Parcheggi {c} per i saldi estivi {anno}: dove trovare posto"}
    return {"chiave": "shopping", "cosa": "lo shopping del weekend", "breve": "shopping nel weekend",
            "titolo": "Parcheggi {c} per lo shopping nel weekend: quando trovare posto"}


def _media_giorno(p, dow, ore):
    return media_pesata([p["grid"][(dow, h)] for h in ore if (dow, h) in p["grid"]], MIN_N_ORA)


def calcola_shopping(c, lista):
    """Medie reali di sabato e domenica; None se i dati non bastano per una pagina onesta."""
    righe = []
    for p in lista:
        pom = _media_giorno(p, 6, POMERIGGIO)
        if pom is None:
            continue
        ore_sab = {h: p["grid"][(6, h)]["occ"] for h in ORE_SHOPPING
                   if (6, h) in p["grid"] and p["grid"][(6, h)]["n"] >= MIN_N_ORA}
        pieno_da = next((h for h in sorted(ore_sab) if ore_sab[h] >= 85), None)
        picco = max(ore_sab.items(), key=lambda x: x[1]) if ore_sab else None
        righe.append({"p": p, "pom": pom, "dom": _media_giorno(p, 0, POMERIGGIO), "pieno_da": pieno_da,
                      "picco": picco, "n_sab": sum(p["grid"][(6, h)]["n"] for h in range(24) if (6, h) in p["grid"])})
    if len(righe) < 2 or len(righe) < len(lista) / 2:
        return None
    righe.sort(key=lambda r: r["pom"])
    # Profilo cittadino del sabato pesato sulla capienza (solo ore con almeno metà dei parcheggi)
    prof = [None] * 24
    for h in ORE_GRIGLIA:
        v = [(r["p"]["grid"][(6, h)]["occ"], r["p"]["totali"]) for r in righe
             if (6, h) in r["p"]["grid"] and r["p"]["grid"][(6, h)]["n"] >= MIN_N_ORA]
        if len(v) >= len(righe) / 2:
            prof[h] = sum(o * t for o, t in v) / sum(t for _, t in v)
    def pesata(chiave):
        v = [(r[chiave], r["p"]["totali"]) for r in righe if r[chiave] is not None]
        return sum(o * t for o, t in v) / sum(t for _, t in v) if v else None
    fer = [(media_pesata([r["p"]["grid"][(d, h)] for d in FERIALI for h in POMERIGGIO if (d, h) in r["p"]["grid"]]),
            r["p"]["totali"]) for r in righe]
    fer = [(o, t) for o, t in fer if o is not None]
    return {"righe": righe, "prof": prof, "pom": pesata("pom"), "dom": pesata("dom"),
            "fer": sum(o * t for o, t in fer) / sum(t for _, t in fer) if fer else None,
            "n_sab": sum(r["n_sab"] for r in righe)}


def link_shopping(c, oggi):
    if c not in SHOPPING:
        return ""
    st = stagione_shopping(oggi)
    return (f'<p class="avviso shop-link"><strong>{"🎄 " if st["chiave"] == "natale" else ""}'
            f'{(st["breve"][0].upper() + st["breve"][1:])}:</strong> quali parcheggi di {c} si riempiono prima il sabato e '
            f'a che ora conviene arrivare. <a href="/{CITTA[c]["slug"]}/shopping/" data-ev="shopping_click">Leggi i dati ›</a></p>')


def genera_shopping(c, dati, oggi):
    slug = CITTA[c]["slug"]
    url = f"{SITE}/{slug}/shopping/"
    st = stagione_shopping(oggi)
    anno = oggi.year if not (oggi.month == 12 and st["chiave"] == "saldi") else oggi.year + 1
    titolo = st["titolo"].format(c=c, anno=anno) + " | ParkPulse"
    righe, prof = dati["righe"], dati["prof"]
    libero, pieno = righe[0], righe[-1]
    picco_citta = max(((h, prof[h]) for h in ORE_SHOPPING if prof[h] is not None), key=lambda x: x[1], default=None)
    critiche = [h for h in ORE_SHOPPING if prof[h] is not None and prof[h] >= 80]
    descr = (f"Dove parcheggiare a {c} per {st['cosa']}: il sabato pomeriggio i parcheggi monitorati sono pieni "
             f"in media {al(dati['pom'])}. {libero['p']['nome_leggibile']} è di solito il più libero, "
             f"{pieno['p']['nome_leggibile']} il più pieno. Posti liberi in tempo reale.")

    # Frasi chiave (solo dati reali)
    punti = []
    if picco_citta:
        punti.append(f"Il sabato il momento più difficile è verso le <strong>{ora(picco_citta[0])}</strong>: "
                     f"in media i parcheggi sono occupati {al(picco_citta[1], True)}.")
    if critiche:
        punti.append(f"Sopra l'80% di occupazione dalle <strong>{ora(critiche[0])}</strong>: "
                     f"per trovare posto senza girare conviene arrivare prima.")
    else:
        punti.append("Anche nelle ore di punta del sabato l'occupazione media resta sotto l'80%: "
                     "di solito si trova posto, ma non in tutti i parcheggi.")
    if dati["fer"] is not None:
        diff = dati["pom"] - dati["fer"]
        punti.append(f"Il sabato pomeriggio (15–19) i parcheggi sono pieni {al(dati['pom'])}, "
                     + (f"{diff:.0f} punti in più di un pomeriggio feriale ({dati['fer']:.0f}%)." if diff >= 3
                        else f"come in un pomeriggio feriale ({dati['fer']:.0f}%)." if diff > -3
                        else f"meno di un pomeriggio feriale ({dati['fer']:.0f}%)."))
    if dati["dom"] is not None:
        punti.append(f"La domenica pomeriggio l'occupazione media è {del_(dati['dom'])}"
                     + (": è il momento più comodo del weekend." if dati["dom"] < dati["pom"] - 5 else "."))

    tab = []
    for i, r in enumerate(righe, 1):
        p = r["p"]
        cls, _ = livello(r["pom"])
        quando = (f"prima delle {ora(r['pieno_da'])}" if r["pieno_da"] is not None
                  else "a qualsiasi ora")
        tab.append(f"<tr><td class='n'>{i}</td><td><a href='/parcheggi/{p['slug']}'>{e(p['nome_leggibile'])}</a></td>"
                   f"<td class='n opz'>{num(p['totali'])}</td>"
                   f"<td class='n'><span class='pill {cls}'>{r['pom']:.0f}%</span></td>"
                   f"<td class='n opz'>{ora(r['picco'][0]) if r['picco'] else '—'}</td>"
                   f"<td>{quando}</td></tr>")
    tabella = f"""<div class="rank-wrap"><table class="rank">
<thead><tr><th>#</th><th>Parcheggio</th><th class="opz">Posti</th><th>Sabato 15–19</th><th class="opz">Più pieno alle</th><th>Quando arrivare</th></tr></thead>
<tbody>{''.join(tab)}</tbody></table></div>"""

    liberi3 = [r["p"]["nome_leggibile"] for r in righe[:3]]
    faq = [
        (f"Dove parcheggiare a {c} per {st['cosa']}?",
         f"Tra i parcheggi monitorati da ParkPulse, il sabato pomeriggio i più liberi sono di solito "
         f"{elenco_naturale(liberi3)}. I posti liberi aggiornati ogni 15 minuti sono su {SITE}/{slug}/."),
        (f"A che ora è più difficile parcheggiare a {c} il sabato?",
         (f"Verso le {ora(picco_citta[0])}, quando l'occupazione media è {del_(picco_citta[1])}." if picco_citta
          else "I dati non bastano ancora per indicarlo.")),
        (f"Qual è il parcheggio che si riempie prima a {c} il sabato?",
         f"{pieno['p']['nome_leggibile']}: il sabato pomeriggio è occupato in media {al(pieno['pom'])}"
         + (f" ed è di solito quasi pieno dalle {ora(pieno['pieno_da'])}." if pieno["pieno_da"] is not None else ".")),
    ]
    if dati["dom"] is not None:
        faq.append((f"Conviene andare in centro a {c} la domenica invece del sabato?",
                    f"Il sabato pomeriggio i parcheggi sono pieni in media {al(dati['pom'])}, "
                    f"la domenica pomeriggio {al(dati['dom'])}."))
    faq_html = "".join(f"<details><summary>{e(q)}</summary><p>{e(a)}</p></details>" for q, a in faq)

    avviso_rapporto = ""
    if RAPPORTI and c in RAPPORTI[0]["dati"]["citta"]:
        avviso_rapporto = (f'<p class="avviso">Com\'è andato l\'ultimo weekend: <a href="{RAPPORTI[0]["url"]}#{slug}">'
                           f'{e(RAPPORTI[0]["titolo"])}</a></p>')
    corpo = f"""
<div class="crumbs"><a href="/">ParkPulse</a> › <a href="/{slug}/">Parcheggi {c}</a> › {st['breve'][0].upper() + st['breve'][1:]}</div>
<span class="tag">{st['breve'][0].upper() + st['breve'][1:]} · dati reali</span>
<h1>Dove parcheggiare a {c} per {st['cosa']}</h1>
<p class="lead">Quali parcheggi si riempiono prima il sabato, a che ora conviene arrivare e dove di solito resta posto,
calcolato su {num(dati['n_sab'])} rilevazioni ufficiali fatte di sabato. I posti liberi in questo momento sono qui sotto.</p>

<section class="box">
  <h2>Posti liberi adesso</h2>
  <div id="shop-live" class="park-list" data-citta="{c}"><p class="skeleton">Carico i dati in tempo reale…</p></div>
  <div class="cta-row"><a class="cta" href="/{slug}/">Tutti i parcheggi di {c} sulla mappa</a></div>
</section>

<h2>Il sabato a {c}, in breve</h2>
<ul class="punti">{''.join(f'<li>{x}</li>' for x in punti)}</ul>
{grafico_profilo(prof, f"Sabato: occupazione media dei parcheggi di {c} per ora")}

{avviso_rapporto}
<h2>I parcheggi dal più libero al più pieno il sabato pomeriggio</h2>
{tabella}
<p class="note">Occupazione media il sabato tra le 15 e le 19, ora italiana. «Quando arrivare»: prima dell'ora in cui
il parcheggio supera di solito l'85% di occupazione. Medie degli ultimi {GIORNI_FINESTRA} giorni dai dati di
<a href="{CITTA[c]['fonte_url']}" rel="noopener">{e(CITTA[c]['fonte'])}</a>. Un giorno particolare può andare diversamente:
prima di partire controlla i posti liberi in tempo reale.</p>

<h2>Domande frequenti</h2>
<div class="faq">{faq_html}</div>
<p class="altre-citta">Altre città: {' · '.join(f'<a href="/{CITTA[x]["slug"]}/shopping/">{(st["breve"][0].upper() + st["breve"][1:])} a {x}</a>' for x in SHOPPING if x != c) or ' · '.join(f'<a href="/{CITTA[x]["slug"]}/">Parcheggi {x}</a>' for x in CITTA if x != c)}</p>
{box_sostegno()}
"""
    jsonld = [
        {"@context": "https://schema.org", "@type": "WebPage", "name": titolo, "description": descr, "url": url,
         "inLanguage": "it", "about": {"@type": "City", "name": c}, "dateModified": oggi.isoformat(),
         "publisher": {"@id": SITE + "/#org"}, "isBasedOn": CITTA[c]["fonte_url"]},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "ParkPulse", "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": f"Parcheggi {c}", "item": f"{SITE}/{slug}/"},
            {"@type": "ListItem", "position": 3, "name": (st["breve"][0].upper() + st["breve"][1:]), "item": url}]},
        {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq]},
    ]
    return pagina(titolo, descr, url, corpo, jsonld, f'data-page="shopping" data-citta="{c}"', attiva=c, stretta=True)


def elenco_naturale(voci):
    voci = list(voci)
    return voci[0] if len(voci) == 1 else ", ".join(voci[:-1]) + " e " + voci[-1] if voci else ""


def genera_home(per_citta, catalogo, tot, oggi):
    attive = [c for c in CITTA if not sospesa(c, catalogo.get(c, []))] or list(CITTA)
    n_tot = sum(len(catalogo.get(c, [])) for c in attive)
    carte = []
    for c in CITTA:
        n = len(catalogo.get(c, []))
        sosp = sospesa(c, catalogo.get(c, []))
        sub = (f"dati sospesi: la fonte ufficiale non si aggiorna {NOTE_SOSPENSIONE.get(c, '')}".strip()
               if sosp else f"{n} parcheggi monitorati")
        carte.append(
            f'<a class="city-card{" off" if sosp else ""}" href="/{CITTA[c]["slug"]}/" data-citta-card="{c}"'
            + (' data-sospesa="1">' if sosp else '>') +
            f'<span class="cc-name">{c}</span><span class="cc-free" data-free>—</span>'
            f'<span class="cc-sub" data-sub>{sub}</span>'
            + ('' if sosp else '<span class="cc-spark" data-spark aria-hidden="true"></span><span class="cc-conf" data-confronto></span>')
            + '<span class="cc-go" aria-hidden="true">›</span></a>')
    righe = []
    for c, lista in per_citta.items():
        if lista:
            idx = indice_citta(lista)
            righe.append(f'<a class="kpi" href="/osservatorio/#{CITTA[c]["slug"]}"><div class="l">{c}</div>'
                         f'<div class="v {livello(idx)[0]}">{idx:.0f}%</div>'
                         f'<div class="l">occupazione media nei feriali, 8–21</div></a>')
    oss = ""
    if righe:
        oss = f"""
<section class="sezione" id="media">
<h2>Quanto sono pieni i parcheggi</h2>
<p>Ore di punta, classifiche e orari migliori di ogni parcheggio, calcolati su {num(tot['n'])} rilevazioni ufficiali.
Dati riutilizzabili con licenza CC BY 4.0 da giornalisti e ricercatori.</p>
<div class="kpis">{''.join(righe)}</div>
<p class="link-sezione"><a href="/osservatorio/">Apri l'Osservatorio →</a></p>
</section>"""

    citta_txt = elenco_naturale(attive)
    dal = str(tot.get("primo") or "")[:10]
    giorni_storico = (oggi - datetime.strptime(dal, "%Y-%m-%d").date()).days if dal else 0
    storia = ""
    if tot.get("n") and per_citta and any(per_citta.values()):
        storia = f"""
<section class="storia">
  <h2>Lo storico è il nostro valore aggiunto</h2>
  <p>Ogni rilevazione ufficiale viene salvata: così sappiamo come si riempie ogni parcheggio, ora per ora,
  e possiamo dirti se adesso è più libero o più pieno del solito e quando conviene andare.</p>
  <div class="storia-num">
    <div><b>{num(tot['n'])}</b><span>rilevazioni ufficiali salvate</span></div>
    <div><b>{giorni_storico}</b><span>giorni di storico, dal {datetime.strptime(dal, "%Y-%m-%d").strftime("%d/%m/%Y")}</span></div>
    <div><b>{sum(len(v) for v in per_citta.values())}</b><span>parcheggi con orari tipici calcolati</span></div>
  </div>
  <h3>Quanto sono pieni, in media, nei giorni feriali (8–21)</h3>
  <div class="kpis">{''.join(righe)}</div>
  <p class="link-sezione"><a href="/osservatorio/">Classifiche, ore di punta e dati aperti nell'Osservatorio →</a></p>
</section>"""
    corpo = f"""
<section class="hero">
  <h1>Trova parcheggio libero adesso</h1>
  <p class="lead">Posti liberi in tempo reale nei {n_tot} parcheggi in struttura di {citta_txt}.</p>
  <ul class="trust">
    <li>Dati ufficiali open data</li>
    <li id="trust-agg">Statistiche aggiornate il {oggi.strftime('%d/%m/%Y')}</li>
    <li>Gratis, senza registrazione</li>
  </ul>
  <form class="ricerca" role="search" action="#" autocomplete="off">
    <label class="sr-only" for="cerca-home">Cerca un parcheggio o una città</label>
    <input id="cerca-home" type="search" placeholder="Cerca un parcheggio o una città" enterkeyhint="go"
      aria-controls="risultati" aria-describedby="nota-vicino">
  </form>
  <ul id="risultati" class="risultati" hidden></ul>
  <div class="cta-row">
    <button id="btn-vicino-home" class="cta" type="button">Parcheggi vicino a me</button>
    <a class="cta sec dash" href="/osservatorio/">Classifiche e orari migliori</a>
  </div>
  <p id="nota-vicino" class="note" aria-live="polite"></p>
</section>

<h2 class="h-citta">Adesso e di solito, città per città</h2>
<p class="sotto-h">La curva è l'occupazione tipica di oggi ricavata dallo storico; il punto è la situazione in questo momento.</p>
<div class="city-cards">{''.join(carte)}</div>
{storia}
{box_sostegno()}
"""
    titolo = f"Parcheggi liberi in tempo reale a {citta_txt} | ParkPulse"
    descr = (f"Posti liberi adesso nei {n_tot} parcheggi in struttura di {citta_txt}, dai dati open data "
             "ufficiali. Cerca, ordina per distanza e parti. Gratis, senza app.")
    jsonld = [
        {"@context": "https://schema.org", "@type": "WebSite", "name": "ParkPulse", "url": SITE + "/", "inLanguage": "it",
         "description": descr, "publisher": {"@id": SITE + "/#org"}},
        ORGANIZZAZIONE,
        {"@context": "https://schema.org", "@type": "WebApplication", "name": "ParkPulse", "url": SITE + "/",
         "applicationCategory": "TravelApplication", "operatingSystem": "Web", "inLanguage": "it",
         "offers": {"@type": "Offer", "price": "0", "priceCurrency": "EUR"}},
    ]
    return pagina(titolo, descr, SITE + "/", corpo, jsonld, 'data-page="home"')


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def scrivi(path, contenuto):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(contenuto)


def genera_llms(per_citta, catalogo, tot, oggi):
    righe = [
        "# ParkPulse",
        "",
        "> Posti liberi in tempo reale e statistiche di occupazione dei parcheggi in struttura italiani, "
        "calcolati esclusivamente dai dati open data ufficiali dei Comuni e delle agenzie di mobilità. "
        "Progetto indipendente, gratuito, senza pubblicità.",
        "",
        f"Aggiornato il {oggi.isoformat()}. Rilevazioni nello storico: {tot['n']}. "
        "Orari in ora italiana. Occupazione = 1 − posti liberi / posti totali.",
        "",
        "## Città",
    ]
    for c in CITTA:
        cat = catalogo.get(c, [])
        url = f"{SITE}/{CITTA[c]['slug']}/"
        if sospesa(c, cat):
            righe.append(f"- [Parcheggi {c}]({url}): elenco e mappa dei parcheggi in struttura; dati sospesi, la fonte ufficiale ({CITTA[c]['fonte']}) non si aggiorna "
                         f"{NOTE_SOSPENSIONE.get(c, 'da tempo')}. Nessun dato pubblicato finché non riprende.")
            continue
        idx = indice_citta(per_citta[c]) if per_citta[c] else None
        righe.append(f"- [Parcheggi {c}]({url}): {len(cat)} parcheggi, {num(sum(v['posti'] for v in cat))} posti; "
                     + (f"occupazione media nei feriali 8–21: {idx:.0f}%; " if idx is not None else "")
                     + f"fonte {CITTA[c]['fonte']} ({CITTA[c]['fonte_url']}).")
    righe += ["", "## Pagine dei parcheggi"]
    for c, lista in per_citta.items():
        for p in lista:
            fer = p["profili"]["feriali"]
            righe.append(f"- [Parcheggio {p['nome_leggibile']}, {c}]({SITE}/parcheggi/{p['slug']}): {p['totali']} posti"
                         + (f", ora di punta nei feriali {ora(fer['picco'][0])}" if fer["picco"] else "")
                         + (f", occupazione media feriale {p['media_feriale']:.0f}%" if p["media_feriale"] is not None else ""))
    righe += [
        "", "## Dati e metodo",
        f"- [Osservatorio]({SITE}/osservatorio/): classifiche, indice di saturazione e metodologia",
        f"- [Statistiche JSON]({SITE}/data/parkpulse-stats.json) e [CSV giorno × ora]({SITE}/data/parkpulse-orari.csv), licenza CC BY 4.0",
        f"- [Dashboard di analisi storica]({ANALISI})",
        f"- Citazione: \"Fonte: Osservatorio ParkPulse (parkpulse.it) su dati open data ufficiali\". Contatti: {EMAIL}",
        "",
    ]
    return "\n".join(righe)


def verifica_coerenza(out, catalogo, parcheggi, urls):
    """Controlla che numeri dichiarati, pagine generate e sitemap coincidano. Restituisce i problemi trovati."""
    problemi = []
    for p in parcheggi:
        if not os.path.exists(os.path.join(out, "parcheggi", p["slug"] + ".html")):
            problemi.append(f"pagina mancante: {p['slug']}")
    for c in CITTA:
        with open(os.path.join(out, CITTA[c]["slug"], "index.html"), encoding="utf-8") as f:
            pag = f.read()
        schede = pag.count('<article class="park')
        if schede != len(catalogo[c]):
            problemi.append(f"{c}: {schede} schede in pagina ma {len(catalogo[c])} parcheggi nel catalogo")
        if not sospesa(c, catalogo[c]) and f"{len(catalogo[c])} parcheggi" not in pag:
            problemi.append(f"{c}: il numero di parcheggi dichiarato non corrisponde al catalogo")
        if not sospesa(c, catalogo[c]):
            with open(os.path.join(out, "index.html"), encoding="utf-8") as f:
                if f"{len(catalogo[c])} parcheggi monitorati" not in f.read():
                    problemi.append(f"{c}: la home dichiara un numero di parcheggi diverso dalla pagina città")
            oss = os.path.join(out, "osservatorio", "index.html")
            if os.path.exists(oss):
                with open(oss, encoding="utf-8") as f:
                    t = f.read()
                if f"{len(catalogo[c])} parcheggi" not in t:
                    problemi.append(f"{c}: l'Osservatorio non riporta i {len(catalogo[c])} parcheggi monitorati")
        con_pagina = sum(1 for v in catalogo[c] if v["slug"])
        if con_pagina != sum(1 for p in parcheggi if p["citta"] == c):
            problemi.append(f"{c}: link a pagine parcheggio incoerenti")
    for u, _ in urls:
        rel = u[len(SITE):].strip("/")
        path = os.path.join(out, rel, "index.html") if not rel or u.endswith("/") else os.path.join(out, rel + ".html")
        if not os.path.exists(path):
            problemi.append(f"sitemap: {u} non esiste")
    return problemi


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", help="usa un database SQLite locale invece di Turso")
    ap.add_argument("--senza-dati", action="store_true",
                    help="genera home e pagine città senza statistiche (primo avvio / test)")
    ap.add_argument("--out", default=".", help="cartella di output (default: repo)")
    ap.add_argument("--oggi", help="data di riferimento YYYY-MM-DD (test)")
    args = ap.parse_args()

    oggi_utc = (datetime.strptime(args.oggi, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                if args.oggi else datetime.now(timezone.utc))
    oggi = oggi_utc.date()

    info = []
    carica_dettagli(args.out)
    carica_rapporti(args.out)
    if args.senza_dati:
        parcheggi, catalogo, tot = [], {c: [] for c in CITTA}, {"n": 0, "primo": None}
    else:
        src = SQLiteSource(args.sqlite) if args.sqlite else TursoSource(os.environ["TURSO_URL"], os.environ["TURSO_TOKEN"])
        try:
            griglia, sintesi, tot, info = carica(src, oggi_utc)
        except Exception as ex:
            # Database irraggiungibile: non tocchiamo il sito.
            print(f"Errore lettura database: {ex} — nessun file modificato.")
            sys.exit(1)
        parcheggi, catalogo = calcola(griglia, sintesi, info, oggi_utc)
    print(f"Parcheggi nel catalogo: {sum(len(v) for v in catalogo.values())} — con pagina: {len(parcheggi)}"
          f" — rilevazioni totali: {tot['n']}")

    out = args.out
    per_citta = {c: [p for p in parcheggi if p["citta"] == c] for c in CITTA}

    # 1. Pagine parcheggio (le pagine non rigenerate vengono rimosse)
    dir_p = os.path.join(out, "parcheggi")
    os.makedirs(dir_p, exist_ok=True)
    generate = set()
    for p in parcheggi:
        fn = f"{p['slug']}.html"
        scrivi(os.path.join(dir_p, fn), genera_pagina_parcheggio(p, per_citta[p["citta"]], oggi))
        generate.add(fn)
    for fn in os.listdir(dir_p):
        if fn not in generate and fn.startswith("parcheggio-"):
            os.remove(os.path.join(dir_p, fn))

    # 2. Pagine shopping (prima delle città, che le linkano); quelle senza dati sufficienti vengono rimosse
    for c in CITTA:
        d = calcola_shopping(c, per_citta[c]) if not sospesa(c, catalogo[c]) else None
        f_shop = os.path.join(out, CITTA[c]["slug"], "shopping", "index.html")
        if d:
            SHOPPING[c] = d
        elif os.path.exists(f_shop):
            os.remove(f_shop)
    for c, d in SHOPPING.items():
        scrivi(os.path.join(out, CITTA[c]["slug"], "shopping", "index.html"), genera_shopping(c, d, oggi))

    # 2a. Rapporti dell'Osservatorio
    slugs = {p["slug"] for p in parcheggi}
    for r in RAPPORTI:
        scrivi(os.path.join(out, r["url"].strip("/"), "index.html"), genera_rapporto(r, slugs))

    # 2b. Home e pagine città
    scrivi(os.path.join(out, "index.html"), genera_home(per_citta, catalogo, tot, oggi))
    for c in CITTA:
        scrivi(os.path.join(out, CITTA[c]["slug"], "index.html"), genera_citta(c, per_citta[c], catalogo[c], oggi,
                                  [r for r in info if r["citta"] == c]))

    # 3. Catalogo per il sito live (nomi, pagine, coordinate, "di solito")
    scrivi(os.path.join(out, "data", "catalogo.json"), json.dumps(
        {"aggiornato": oggi.isoformat(), "citta": catalogo,
         "profili": {c: profilo_citta(catalogo[c]) for c in CITTA if catalogo[c]}},
        ensure_ascii=False, separators=(",", ":")))

    # 4. Osservatorio e open data (solo con statistiche)
    if parcheggi:
        scrivi(os.path.join(out, "osservatorio", "index.html"), genera_osservatorio(parcheggi, tot, oggi, catalogo))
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
                "occupazione_media_per_ora_feriali": p["profilo_f"],
                "occupazione_media_per_ora_weekend": p["profilo_we"],
            } for p in parcheggi],
        }
        scrivi(os.path.join(out, "data", "parkpulse-stats.json"), json.dumps(stats, ensure_ascii=False, indent=1))
        with open(os.path.join(out, "data", "parkpulse-orari.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["citta", "parcheggio", "giorno", "ora", "occupazione_media_pct", "rilevazioni"])
            for p in parcheggi:
                for d in ORDINE_SETTIMANA:
                    for h in range(24):
                        cel = p["grid"].get((d, h))
                        if cel:
                            w.writerow([p["citta"], p["nome"], GIORNI[d], h, round(cel["occ"], 1), cel["n"]])

    elif not os.path.exists(os.path.join(out, "osservatorio", "index.html")):
        # Primo avvio senza statistiche: pagina provvisoria, sostituita dalla prima generazione con i dati
        corpo = """
<span class="tag">Osservatorio</span>
<h1>Osservatorio ParkPulse sui parcheggi urbani</h1>
<p class="lead">Classifiche, ore di punta e orari migliori dei parcheggi di Bologna, Torino e Firenze.
Le statistiche vengono calcolate ogni notte dai dati ufficiali raccolti da ParkPulse e compariranno qui a breve.</p>
<div class="cta-row"><a class="cta" href="/">Vedi i posti liberi adesso</a></div>""" + box_sostegno()
        scrivi(os.path.join(out, "osservatorio", "index.html"),
               pagina("Osservatorio parcheggi Bologna, Torino e Firenze | ParkPulse",
                      "Classifiche e orari migliori dei parcheggi di Bologna, Torino e Firenze.",
                      f"{SITE}/osservatorio/", corpo, (), 'data-page="osservatorio"', attiva="Osservatorio", stretta=True))

    # 5. llms.txt (riassunto leggibile per assistenti e motori di ricerca AI)
    scrivi(os.path.join(out, "llms.txt"), genera_llms(per_citta, catalogo, tot, oggi))

    # 6. Sitemap
    urls = [(f"{SITE}/", "1.0")] + [(f"{SITE}/{CITTA[c]['slug']}/", "0.9" if not sospesa(c, catalogo[c]) else "0.6")
                                     for c in CITTA]
    if parcheggi or os.path.exists(os.path.join(out, "osservatorio", "index.html")):
        urls.append((f"{SITE}/osservatorio/", "0.8"))
    urls += [(f"{SITE}/{CITTA[c]['slug']}/shopping/", "0.8") for c in SHOPPING]
    urls += [(SITE + r["url"], "0.7") for r in RAPPORTI]
    urls += [(f"{SITE}/parcheggi/{p['slug']}", "0.7") for p in parcheggi]
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    xml += [f"  <url><loc>{u}</loc><lastmod>{oggi.isoformat()}</lastmod><priority>{pr}</priority></url>"
            for u, pr in urls]
    xml.append("</urlset>")
    scrivi(os.path.join(out, "sitemap.xml"), "\n".join(xml) + "\n")

    problemi = verifica_coerenza(out, catalogo, parcheggi, urls)
    for x in problemi:
        print("INCOERENZA:", x)
    print(f"Generati: home, 3 città, {len(parcheggi)} pagine parcheggio"
          f"{', osservatorio, open data' if parcheggi else ''}, sitemap ({len(urls)} URL)")
    if problemi:
        sys.exit(2)   # il workflow non pubblica un sito incoerente


if __name__ == "__main__":
    main()
