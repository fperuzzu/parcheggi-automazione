"""Esplora (in sola lettura) le fonti open data dei parcheggi di Firenze e stampa cosa contengono.
Serve a trovare una fonte aggiornata quando datastore.comune.fi.it/od/ParkFreeSpot.json è ferma."""
import json
import re
import requests

UA = {"User-Agent": "ParkPulseBot/2.0 (+https://parkpulse.it)", "Accept": "application/json, */*"}
CKAN = ["https://opendata.comune.fi.it/api/3/action", "https://data.comune.fi.it/api/3/action"]
visti = set()


def get(url, **kw):
    try:
        r = requests.get(url, headers=UA, timeout=30, **kw)
        return r
    except Exception as e:
        print(f"   ✗ {url}: {e.__class__.__name__}")
        return None


def mostra(url):
    if url in visti:
        return
    visti.add(url)
    r = get(url)
    if r is None:
        return
    print(f"\n── {url}\n   HTTP {r.status_code} · {r.headers.get('content-type')} · {len(r.content)} byte")
    testo = r.text[:200000]
    date = sorted(set(re.findall(r"20\d\d-\d\d-\d\d[T ]\d\d:\d\d", testo)))
    if date:
        print(f"   date trovate: {date[:3]} … {date[-3:]} ({len(date)} diverse)")
    try:
        j = r.json()
        lst = j if isinstance(j, list) else j.get("features") or j.get("result") or j
        if isinstance(lst, list) and lst:
            print(f"   {len(lst)} elementi; primo: {json.dumps(lst[0], ensure_ascii=False)[:700]}")
        else:
            print("   " + json.dumps(j, ensure_ascii=False)[:700])
    except Exception:
        print("   " + testo[:500].replace("\n", " "))


for base in CKAN:
    r = get(f"{base}/package_search", params={"q": "parcheggi posti liberi", "rows": 50})
    if r is None or r.status_code != 200:
        print(f"{base}: {r.status_code if r is not None else 'errore'}")
        continue
    pacchetti = r.json()["result"]["results"]
    print(f"\n=== {base}: {len(pacchetti)} dataset")
    for p in pacchetti:
        print(f"\n# {p['name']} — modificato {p.get('metadata_modified')}")
        for res in p.get("resources", []):
            print(f"   risorsa: {res.get('format')} {res.get('url')} (modificata {res.get('last_modified') or res.get('metadata_modified')})")
    for p in pacchetti:
        for res in p.get("resources", []):
            u = res.get("url") or ""
            if u.startswith("http") and (res.get("format") or "").upper() in ("JSON", "GEOJSON", "CSV", "XML", "API", ""):
                mostra(u)
    break

for u in ["https://datastore.comune.fi.it/od/ParkFreeSpot.json",
          "https://datigis.comune.fi.it/json/fipark_posti_liberi.geojson",
          "https://datigis.comune.fi.it/fipark_posti_liberi.geojson",
          "https://www.firenzeparcheggi.it/"]:
    mostra(u)


# Pagine HTML: estrae i link a dati (json, geojson, api) e il testo vicino a "liberi"
PAGINE = ["https://opendata.comune.fi.it/page_dataset_show?id=dati-in-tempo-reale-sui-posti-liberi-nei-parcheggi-di-firenze",
          "https://opendata.comune.fi.it/page_dataset_show?id=dati-in-tempo-reale-sui-posti-liberi-nei-parcheggi-di-firenze-fortezza",
          "https://www.firenzeparcheggi.it/"]
trovati = []
for pg in PAGINE:
    r = get(pg)
    if r is None:
        continue
    h = r.text
    print(f"\n### {pg} → HTTP {r.status_code}, {len(h)} byte")
    link = sorted(set(re.findall(r"""(?:href|src|url|data-[a-z-]+)\s*[=:]\s*["']([^"'\s>]+)""", h)))
    for l in link:
        if re.search(r"json|geojson|/api|posti|disponib|park|ajax|wp-json|admin-ajax", l, re.I):
            print("   link:", l)
            if l.startswith("/"):
                l = re.match(r"https?://[^/]+", pg).group(0) + l
            if l.startswith("http") and re.search(r"json|/api|posti|ajax", l, re.I):
                trovati.append(l)
    for m in list(re.finditer(r"liber", h, re.I))[:8]:
        frammento = re.sub(r"<[^>]+>", " ", h[max(0, m.start() - 200):m.start() + 200])
        print("   …" + re.sub(r"\s+", " ", frammento) + "…")
for u in trovati[:30]:
    mostra(u)
