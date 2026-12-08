"""
motore_db.py  —  Scraper parcheggi → Turso (SQLite cloud)
──────────────────────────────────────────────────────────
Variabili d'ambiente richieste:
  TURSO_URL    → libsql://nome-db-utente.turso.io
  TURSO_TOKEN  → token dal dashboard Turso

Uso:
  python motore_db.py
  python motore_db.py --pulisci --retention 730
"""

import os
import json
import requests
import xml.etree.ElementTree as ET
import logging
import time
import argparse
from datetime import datetime, timezone
from typing import Optional

# ─────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────
TURSO_URL   = os.environ["TURSO_URL"]
TURSO_TOKEN = os.environ["TURSO_TOKEN"]

MAX_RETRIES = 3
RETRY_DELAY = 4
TIMEOUT     = 15

# ─────────────────────────────────────────────
# LOGGING
# ─────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("scraper.log", encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)


# ─────────────────────────────────────────────
# DATABASE — Turso via HTTP API (zero dipendenze native)
# Docs: https://docs.turso.tech/sdk/http/reference
# ─────────────────────────────────────────────
class TursoDB:
    def __init__(self, url: str, token: str):
        self.base    = url.replace("libsql://", "https://")
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type":  "application/json",
        }

    def _run(self, requests_list: list) -> dict:
        # Crea copia per non modificare la lista originale
        payload = list(requests_list) + [{"type": "close"}]
        r = requests.post(
            f"{self.base}/v2/pipeline",
            json={"requests": payload},
            headers=self.headers,
            timeout=30,
        )
        if not r.ok:
            log.error("  Turso HTTP %s: %s", r.status_code, r.text[:300])
        r.raise_for_status()
        return r.json()

    def _stmt(self, sql: str, params: list = None) -> dict:
        stmt = {"type": "execute", "stmt": {"sql": sql}}
        if params:
            # Turso vuole sempre "value" come stringa
            stmt["stmt"]["args"] = [
                {"type": "text", "value": str(p)}
                for p in params
            ]
        return stmt

    def execute(self, sql: str, params: list = None) -> dict:
        return self._run([self._stmt(sql, params)])

    def executemany(self, sql: str, params_list: list) -> None:
        if not params_list:
            return
        self._run([self._stmt(sql, p) for p in params_list])


def init_db(db: TursoDB) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS storico (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            citta     TEXT    NOT NULL,
            nome      TEXT    NOT NULL,
            liberi    INTEGER,
            totali    INTEGER,
            timestamp TEXT    NOT NULL
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_storico_citta_ts
        ON storico (citta, timestamp)
    """)
    # Anagrafica parcheggi (coordinate + capacità) — usata dalla dashboard
    # quando le API live non rispondono e dal generatore delle pagine SEO.
    db.execute("""
        CREATE TABLE IF NOT EXISTS parcheggi_info (
            citta  TEXT NOT NULL,
            nome   TEXT NOT NULL,
            lat    REAL,
            lon    REAL,
            totali INTEGER,
            aggiornato TEXT,
            PRIMARY KEY (citta, nome)
        )
    """)


def salva_info(db: "TursoDB", infos: list) -> None:
    """infos: lista di (citta, nome, lat, lon, totali, timestamp)."""
    for citta, nome, lat, lon, _tot, _ts in infos:
        p = LIVE.get(citta, {}).get("parcheggi", {}).get(nome)
        if p is not None:
            p["lat"], p["lon"] = lat, lon
    infos = [i for i in infos if i[2] is not None and i[3] is not None]
    if not infos:
        return
    try:
        db.executemany(
            "INSERT OR REPLACE INTO parcheggi_info (citta, nome, lat, lon, totali, aggiornato) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            infos,
        )
    except Exception as e:  # l'anagrafica non deve mai bloccare lo storico
        log.warning("  ⚠ parcheggi_info non aggiornata: %s", e)


def valida(citta: str, nome: str, liberi, totali) -> Optional[tuple]:
    try:
        lib = int(liberi); tot = int(totali)
        if tot <= 0 or lib < 0 or lib > tot:
            log.warning("  ⚠ Anomalia — %s › %s (lib=%s tot=%s)", citta, nome, liberi, totali)
            return None
        return lib, tot
    except (ValueError, TypeError) as e:
        log.warning("  ⚠ Non convertibile — %s › %s: %s", citta, nome, e)
        return None


# Snapshot dell'ultima lettura, pubblicato come live.json (fallback del sito
# quando il Cloudflare Worker non è disponibile).
LIVE: dict = {}


def _registra_live(records: list) -> None:
    for citta, nome, lib, tot, ts in records:
        c = LIVE.setdefault(citta, {"aggiornato": ts.replace(" ", "T") + "Z", "parcheggi": {}})
        c["parcheggi"][nome] = {"nome": nome, "liberi": lib, "totali": tot, "lat": None, "lon": None}


def _ultimo_ts(db: "TursoDB", citta: str) -> Optional[str]:
    try:
        res = db.execute("SELECT MAX(timestamp) FROM storico WHERE citta = ?", [citta])
        v = res["results"][0]["response"]["result"]["rows"][0][0]
        return v.get("value")
    except Exception:
        return None


def salva_batch(db: TursoDB, records: list) -> int:
    if not records:
        return 0
    _registra_live(records)
    # Se il Cloudflare Worker ha già salvato una lettura negli ultimi 8 minuti,
    # non duplichiamo lo storico (i due sistemi possono girare insieme).
    citta, now = records[0][0], records[0][4]
    ultimo = _ultimo_ts(db, citta)
    if ultimo:
        try:
            delta = (datetime.strptime(now, "%Y-%m-%d %H:%M:%S")
                     - datetime.strptime(ultimo[:19], "%Y-%m-%d %H:%M:%S")).total_seconds()
            if 0 <= delta < 8 * 60:
                log.info("  · %s: lettura recente già presente (%s), storico non duplicato", citta, ultimo)
                return 0
        except ValueError:
            pass
    db.executemany(
        "INSERT INTO storico (citta, nome, liberi, totali, timestamp) VALUES (?, ?, ?, ?, ?)",
        records
    )
    return len(records)


# ─────────────────────────────────────────────
# HTTP con retry
# ─────────────────────────────────────────────
def get_with_retry(url: str, headers: dict = None, parse: str = "json"):
    base_headers = {"User-Agent": "Mozilla/5.0 (compatible; ParcheggiBot/1.0)"}
    if headers:
        base_headers.update(headers)
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = requests.get(url, headers=base_headers, timeout=TIMEOUT, allow_redirects=True)
            r.raise_for_status()
            return r.json() if parse == "json" else r.content
        except requests.exceptions.Timeout:
            log.warning("  Timeout (%d/%d): %s", attempt, MAX_RETRIES, url)
        except requests.exceptions.HTTPError as e:
            code = e.response.status_code
            log.warning("  HTTP %s (%d/%d): %s", code, attempt, MAX_RETRIES, url)
            if code in (404, 403, 401):
                break
        except requests.exceptions.RequestException as e:
            log.warning("  Rete (%d/%d): %s", attempt, MAX_RETRIES, type(e).__name__)
        if attempt < MAX_RETRIES:
            time.sleep(RETRY_DELAY * attempt)
    log.error("  ✗ Fallito: %s", url)
    return None


# ─────────────────────────────────────────────
# BOLOGNA
# ─────────────────────────────────────────────
def aggiorna_bologna(db: TursoDB, now: str) -> int:
    data = get_with_retry(
        "https://opendata.comune.bologna.it/api/explore/v2.1/catalog/"
        "datasets/disponibilita-parcheggi-vigente/records?limit=50"
    )
    if not data:
        log.error("✗ Bologna: nessun dato"); return 0

    records, infos = [], []
    for rec in data.get("results", []):
        nome = rec.get("parcheggio")
        v = valida("Bologna", nome, rec.get("posti_liberi"), rec.get("posti_totali"))
        if nome and v:
            records.append(("Bologna", nome, v[0], v[1], now))
            coord = rec.get("coordinate") or {}
            infos.append(("Bologna", nome, coord.get("lat"), coord.get("lon"), v[1], now))

    n = salva_batch(db, records)
    salva_info(db, infos)
    log.info("✓ Bologna: %d salvati", n)
    return n


# ─────────────────────────────────────────────
# TORINO
# ─────────────────────────────────────────────
def aggiorna_torino(db: TursoDB, now: str) -> int:
    NS  = "{https://simone.5t.torino.it/ns/traffic_data.xsd}"
    raw = None
    for url in ["https://opendata.5t.torino.it/get_pk", "http://opendata.5t.torino.it/get_pk"]:
        raw = get_with_retry(url, {"Accept": "application/xml, text/xml, */*"}, "bytes")
        if raw:
            break
    if not raw or b"<html" in raw[:200].lower():
        log.error("✗ Torino: nessun dato"); return 0

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        log.error("✗ Torino: XML non valido — %s", e); return 0

    records, infos = [], []
    for pk in root.iter(f"{NS}PK_data"):
        a = pk.attrib
        def gv(*keys):
            for k in keys:
                v = a.get(k) or pk.findtext(f"{NS}{k}")
                if v is not None: return v
            return None
        nome   = gv("Name", "name")
        liberi = gv("Free", "free", "free_slots")
        totali = gv("Total", "total", "total_slots")
        if not nome or liberi is None or totali is None:
            continue
        v = valida("Torino", nome, liberi, totali)
        if v:
            records.append(("Torino", nome, v[0], v[1], now))
            try:
                lat, lon = float(gv("lat", "Lat")), float(gv("lng", "Lng"))
            except (TypeError, ValueError):
                lat = lon = None
            infos.append(("Torino", nome, lat, lon, v[1], now))

    n = salva_batch(db, records)
    salva_info(db, infos)
    log.info("✓ Torino: %d salvati", n)
    return n


# ─────────────────────────────────────────────
# FIRENZE
# ─────────────────────────────────────────────
# Fonte principale (dal 12/2026): dataset open data del Comune "Dati in tempo reale sui posti liberi
# nei parcheggi di Firenze - posti liberi" (GeoJSON, dati Firenze Parcheggi, licenza CC-BY 4.0).
# Contiene posti liberi, capienza (posti_disponibili), indirizzo e ora di aggiornamento (ora italiana).
# L'indirizzo del file può cambiare: lo si ricava dall'API del portale, con l'ultimo noto come riserva.
FIRENZE_API = ("https://data.comune.fi.it/datastore/api/package_show"
               "?id=dati-in-tempo-reale-sui-posti-liberi-nei-parcheggi-di-firenze-posti-liberi")
FIRENZE_GEOJSON = ("https://data.comune.fi.it/datastore/download.php"
                   "?id=6301&type=99&format=url&file_format=geojson&file_id=23101")
FIRENZE_MAX_ORE = 6   # dati più vecchi = fonte ferma: non si salvano

# Fonte storica (ferma dal 01/09/2026), usata solo se la principale non risponde.
# Non fornisce la capienza: questi valori sono stime e servono solo a questa riserva.
FIRENZE_CAPACITA = {
    "Parterre": 630, "Palazzo": 480, "Oltrarno": 392, "Fortezza": 650,
    "Santa Maria Novella": 600, "Careggi": 900, "Beccaria": 800, "Alberti": 540,
    "San Lorenzo": 165, "Ambrogio": 398, "Porta al Prato": 490, "Pieraccini": 800,
}


def _ora_italiana_a_utc(testo: str) -> Optional[datetime]:
    """'08-12-2026 15:15' (ora italiana) → datetime UTC senza fuso."""
    from zoneinfo import ZoneInfo
    try:
        locale = datetime.strptime(testo.strip(), "%d-%m-%Y %H:%M").replace(tzinfo=ZoneInfo("Europe/Rome"))
    except (ValueError, AttributeError):
        return None
    return locale.astimezone(timezone.utc).replace(tzinfo=None)


def leggi_firenze_opendata() -> Optional[list]:
    """Legge il GeoJSON aggiornato. Restituisce [(nome, liberi, totali, lat, lon, agg_utc)] o None."""
    url = FIRENZE_GEOJSON
    meta = get_with_retry(FIRENZE_API)
    try:
        risorse = (meta.get("result") or meta).get("resources") or []
        url = next((r["url"] for r in risorse if "geojson" in (r.get("format") or "").lower()), url)
    except (AttributeError, KeyError, TypeError):
        pass
    data = get_with_retry(url, {"Accept": "application/geo+json, application/json, */*"})
    if not data or not isinstance(data, dict):
        return None
    out = []
    for f in data.get("features") or []:
        pr = f.get("properties") or {}
        coord = (f.get("geometry") or {}).get("coordinates") or [None, None]
        out.append((pr.get("nome"), pr.get("posti_liberi"), pr.get("posti_disponibili"),
                    coord[1], coord[0], _ora_italiana_a_utc(str(pr.get("aggiornamento") or ""))))
    return out or None


def leggi_firenze_storica() -> Optional[list]:
    data = None
    for url in ["https://datastore.comune.fi.it/od/ParkFreeSpot.json",
                "http://datastore.comune.fi.it/od/ParkFreeSpot.json"]:
        data = get_with_retry(url, {"Accept": "application/json, */*"})
        if data: break
    if not data:
        return None
    out = []
    for feat in (data if isinstance(data, list) else data.get("features", [])):
        pr = feat.get("properties", feat) if isinstance(feat, dict) else {}
        nome = pr.get("Name") or pr.get("name")
        if not nome:
            continue
        try:
            agg = datetime.fromisoformat(str(pr.get("UpdateDate"))[:19])
        except ValueError:
            agg = None
        tot = next((c for k, c in FIRENZE_CAPACITA.items() if k.lower() in nome.lower()), None)
        out.append((nome, pr.get("FreeSpot"), tot, pr.get("Latitude"), pr.get("Longitude"), agg))
    return out or None


def _fresca(righe: list) -> bool:
    date = [r[5] for r in righe if r[5]]
    if not date:
        return False
    eta = (datetime.now(timezone.utc).replace(tzinfo=None) - max(date)).total_seconds() / 3600
    if eta > FIRENZE_MAX_ORE:
        log.warning("  · Firenze: dati fermi dal %s UTC (%.0f ore fa)", max(date), eta)
        return False
    return True


def aggiorna_firenze(db: TursoDB, now: str) -> int:
    righe, fonte = leggi_firenze_opendata(), "open data posti liberi"
    if not righe or not _fresca(righe):
        righe, fonte = leggi_firenze_storica(), "ParkFreeSpot (riserva)"
    if not righe:
        log.error("✗ Firenze: nessun dato"); return 0
    # La fonte a volte si blocca e ripete sempre gli stessi valori: se è ferma non salviamo nulla,
    # altrimenti lo storico si riempie di dati falsi.
    if not _fresca(righe):
        log.error("✗ Firenze: tutte le fonti sono ferme, nessun dato salvato"); return 0

    records, infos = [], []
    for nome, liberi, totali, lat, lon, _agg in righe:
        if not nome or liberi is None:
            continue
        if not totali:
            log.info("  · Firenze › %s: capienza sconosciuta, saltato", nome)
            continue
        v = valida("Firenze", nome, liberi, totali)   # es. liberi > capienza: dato scartato, non corretto
        if v:
            records.append(("Firenze", nome, v[0], v[1], now))
        # L'anagrafica (posizione e capienza ufficiale) si aggiorna anche se la lettura è anomala
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            lat = lon = None
        if fonte.startswith("open data"):
            infos.append(("Firenze", nome, lat, lon, int(totali), now))
    raw_list = righe
    log.info("  · Firenze: fonte %s", fonte)

    n = salva_batch(db, records)
    salva_info(db, infos)
    log.info("✓ Firenze: %d salvati su %d record", n, len(raw_list))
    return n


# ─────────────────────────────────────────────
# PULIZIA
# ─────────────────────────────────────────────
def pulisci_vecchi(db: TursoDB, giorni: int = 30) -> None:
    cutoff = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "DELETE FROM storico WHERE timestamp < datetime(?, '-' || ? || ' days')",
        [cutoff, str(giorni)]
    )
    log.info("🗑  Pulizia: record > %d giorni rimossi", giorni)


# ─────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────
def esegui(pulisci: bool = False, giorni_retention: int = 730, live_json: str = "") -> dict:
    start = time.time()
    log.info("═" * 55)
    log.info("Avvio  %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    db  = TursoDB(TURSO_URL, TURSO_TOKEN)
    init_db(db)
    # Timestamp sempre in UTC (i runner GitHub sono in UTC): la conversione
    # in ora italiana avviene in lettura (dashboard e generatore pagine).
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    stats = {
        "timestamp": now,
        "bologna":   aggiorna_bologna(db, now),
        "torino":    aggiorna_torino(db, now),
        "firenze":   aggiorna_firenze(db, now),
        "durata_s":  0.0,
    }
    if pulisci:
        pulisci_vecchi(db, giorni_retention)

    if live_json:
        dati = {"aggiornato": now.replace(" ", "T") + "Z", "fonte": "github-actions",
                "citta": {c: {"aggiornato": v["aggiornato"], "parcheggi": list(v["parcheggi"].values())}
                          for c, v in LIVE.items()}}
        with open(live_json, "w", encoding="utf-8") as f:
            json.dump(dati, f, ensure_ascii=False, separators=(",", ":"))
        log.info("live.json scritto (%d città)", len(LIVE))

    stats["durata_s"] = round(time.time() - start, 2)
    log.info("Done in %.2fs — BO:%d TO:%d FI:%d",
             stats["durata_s"], stats["bologna"], stats["torino"], stats["firenze"])
    log.info("═" * 55)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pulisci",   action="store_true")
    parser.add_argument("--retention", type=int, default=730)
    parser.add_argument("--live-json", default="", help="scrive anche lo snapshot live in questo file")
    args = parser.parse_args()
    esegui(pulisci=args.pulisci, giorni_retention=args.retention, live_json=args.live_json)
