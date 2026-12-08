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


# Dataset del Comune: risorse elencate dall'API del portale (data.comune.fi.it/datastore/api)
API = "https://data.comune.fi.it/datastore/api/package_show"
BASE_ID = "dati-in-tempo-reale-sui-posti-liberi-nei-parcheggi-di-firenze"
SUFFISSI = ["", "-posti-liberi", "-alberti", "-beccaria", "-careggi", "-fortezza", "-oltrarno", "-palazzo-giustizia",
            "-parterre", "-pieraccini", "-san-lorenzo", "-santambrogio", "-stazione-binario-16", "-stazione-smn",
            "-porta-al-prato"]
risorse = []
for suf in SUFFISSI:
    r = get(API, params={"id": BASE_ID + suf})
    if r is None or r.status_code != 200:
        print(f"package_show {suf or '(principale)'}: {r.status_code if r is not None else 'errore'}")
        continue
    try:
        j = r.json()
    except Exception:
        print(f"package_show {suf}: risposta non JSON: {r.text[:200]}")
        continue
    res = (j.get("result") or j).get("resources") or []
    print(f"\n# dataset {suf or '(principale)'}: {len(res)} risorse, modificato {(j.get('result') or j).get('metadata_modified')}")
    for x in res:
        print(f"   {x.get('format')} {x.get('url')} (ultima modifica {x.get('last_modified') or x.get('metadata_modified')})")
        if x.get("url", "").startswith("http"):
            risorse.append(x["url"])
for u in risorse:
    mostra(u)

# Pagine del gestore (Fipark): c'è un dato di disponibilità? (solo per capire, non per riuso)
for pg in ["https://www.fipark.com/parcheggi/stazione-santa-maria-novella/", "https://www.fipark.com/parcheggi/"]:
    r = get(pg)
    if r is None:
        continue
    h = r.text
    print(f"\n### {pg} → HTTP {r.status_code}, {len(h)} byte")
    for m in list(re.finditer(r"liber|disponibil|posti", h, re.I))[:10]:
        print("   …" + re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h[max(0, m.start() - 150):m.start() + 150])) + "…")
    for l in sorted(set(re.findall(r"(https?://[^\"' ]*(?:api|json|ajax|posti)[^\"' ]*)", h)))[:20]:
        print("   url:", l)

# Dettaglio del dataset aggiornato: licenza e contenuto completo
r = get(API, params={"id": BASE_ID + "-posti-liberi"})
if r is not None and r.status_code == 200:
    j = r.json(); meta = j.get("result") or j
    print("\n=== LICENZA:", json.dumps({k: meta.get(k) for k in ("license_id", "license_title", "license_url", "license_type", "author", "maintainer", "notes")}, ensure_ascii=False)[:1500])
    for x in meta.get("resources") or []:
        print("=== RISORSA:", json.dumps({k: x.get(k) for k in ("url", "format", "license_type", "license", "name", "description")}, ensure_ascii=False)[:800])
        rr = get(x["url"])
        if rr is not None:
            print("=== CONTENUTO:")
            print(rr.text)
