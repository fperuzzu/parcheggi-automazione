/**
 * ParkPulse — Cloudflare Worker
 *
 *  GET /api/live            → posti liberi di tutte le città, letti in tempo reale dalle
 *                             fonti ufficiali (cache 60 s, CORS aperto)
 *  GET /api/live?citta=Torino
 *  cron ogni 10 minuti      → salva una lettura nello storico Turso (tabella `storico`)
 *                             e aggiorna l'anagrafica `parcheggi_info`
 *
 * Segreti (wrangler secret put): TURSO_URL, TURSO_TOKEN
 */

const UA = "Mozilla/5.0 (compatible; ParkPulseBot/2.0; +https://parkpulse.it)";
const CACHE_SECONDI = 60;

// L'API di Firenze non fornisce la capienza: stessi valori di motore_db.py.
// I parcheggi con capienza sconosciuta vengono esclusi (non inventiamo il totale).
const FIRENZE_CAPACITA = {
  "Parterre": 630, "Palazzo": 480, "Oltrarno": 392, "Fortezza": 650,
  "Santa Maria Novella": 600, "Careggi": 900, "Beccaria": 800, "Alberti": 540,
  "San Lorenzo": 165, "Ambrogio": 398, "Porta al Prato": 490, "Pieraccini": 800,
};

// ─── Utility ────────────────────────────────────────────────────────────────
async function getConTimeout(url, accept, ms = 12000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), ms);
  try {
    const r = await fetch(url, { headers: { "User-Agent": UA, "Accept": accept }, signal: ctrl.signal });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r;
  } finally {
    clearTimeout(t);
  }
}

function valido(liberi, totali) {
  const l = parseInt(liberi, 10), t = parseInt(totali, 10);
  if (!Number.isFinite(l) || !Number.isFinite(t) || t <= 0 || l < 0 || l > t) return null;
  return [l, t];
}

function num(x) {
  const v = parseFloat(x);
  return Number.isFinite(v) ? v : null;
}

// ─── Fonti ──────────────────────────────────────────────────────────────────
export async function leggiBologna() {
  const url = "https://opendata.comune.bologna.it/api/explore/v2.1/catalog/datasets/" +
              "disponibilita-parcheggi-vigente/records?limit=50";
  const data = await (await getConTimeout(url, "application/json")).json();
  const out = [];
  for (const rec of data.results || []) {
    const v = valido(rec.posti_liberi, rec.posti_totali);
    if (!rec.parcheggio || !v) continue;
    const c = rec.coordinate || {};
    out.push({ nome: rec.parcheggio, liberi: v[0], totali: v[1], lat: num(c.lat), lon: num(c.lon) });
  }
  return out;
}

export function parseTorino(xml) {
  // <PK_data Name="X" Free="12" Total="200" lat="45.0" lng="7.6" .../> (con o senza prefisso)
  const out = [];
  const reTag = /<(?:[\w-]+:)?PK_data\b([^>]*)>/g;
  const reAttr = /([\w:-]+)\s*=\s*"([^"]*)"/g;
  let m;
  while ((m = reTag.exec(xml))) {
    const a = {};
    let k;
    while ((k = reAttr.exec(m[1]))) a[k[1].toLowerCase()] = k[2];
    const nome = a.name;
    const v = valido(a.free ?? a.free_slots, a.total ?? a.total_slots);
    if (!nome || !v) continue;
    out.push({ nome, liberi: v[0], totali: v[1], lat: num(a.lat), lon: num(a.lng ?? a.lon) });
  }
  return out;
}

export async function leggiTorino() {
  for (const url of ["https://opendata.5t.torino.it/get_pk", "http://opendata.5t.torino.it/get_pk"]) {
    try {
      const txt = await (await getConTimeout(url, "application/xml, text/xml, */*")).text();
      if (txt.slice(0, 200).toLowerCase().includes("<html")) continue;
      const out = parseTorino(txt);
      if (out.length) return out;
    } catch (e) { /* prova l'URL successivo */ }
  }
  throw new Error("Torino: nessun dato");
}

// La fonte di Firenze a volte smette di aggiornarsi e ripete sempre gli stessi valori
// (campo UpdateDate fermo). Oltre questa soglia i dati vengono scartati.
const FIRENZE_MAX_ORE = 6;

export function parseFirenze(data, adesso = Date.now()) {
  const lista = Array.isArray(data) ? data : (data.features || []);
  const out = [];
  let ultimo = null;
  for (const f of lista) {
    const p = (f && f.properties) || f || {};
    const t = Date.parse(p.UpdateDate || "");
    if (Number.isFinite(t) && (ultimo === null || t > ultimo)) ultimo = t;
  }
  if (ultimo !== null && adesso - ultimo > FIRENZE_MAX_ORE * 3600 * 1000) {
    throw new Error("fonte ferma dal " + new Date(ultimo).toISOString().slice(0, 10));
  }
  for (const f of lista) {
    const p = (f && f.properties) || f || {};
    const nome = p.Name || p.name;
    const lib = p.FreeSpot ?? p.free_spot;
    if (!nome || lib == null) continue;
    const chiave = Object.keys(FIRENZE_CAPACITA).find(k => nome.toLowerCase().includes(k.toLowerCase()));
    if (!chiave) continue;
    const v = valido(lib, FIRENZE_CAPACITA[chiave]);
    if (!v) continue;
    out.push({ nome, liberi: v[0], totali: v[1], lat: num(p.Latitude ?? p.latitude), lon: num(p.Longitude ?? p.longitude) });
  }
  return out;
}

export async function leggiFirenze() {
  let errore = new Error("Firenze: nessun dato");
  for (const url of ["https://datastore.comune.fi.it/od/ParkFreeSpot.json", "http://datastore.comune.fi.it/od/ParkFreeSpot.json"]) {
    let data;
    try {
      data = await (await getConTimeout(url, "application/json, */*")).json();
    } catch (e) { errore = e; continue; /* prova l'URL successivo */ }
    const out = parseFirenze(data);   // se la fonte è ferma l'errore arriva al chiamante
    if (out.length) return out;
  }
  throw errore;
}

const FONTI = { Bologna: leggiBologna, Torino: leggiTorino, Firenze: leggiFirenze };

export async function leggiTutto(citta) {
  const nomi = citta ? [citta] : Object.keys(FONTI);
  const adesso = new Date().toISOString().slice(0, 19) + "Z";
  const ris = await Promise.allSettled(nomi.map(c => FONTI[c]()));
  const out = { aggiornato: adesso, fonte: "worker", citta: {} };
  ris.forEach((r, i) => {
    out.citta[nomi[i]] = r.status === "fulfilled"
      ? { aggiornato: adesso, parcheggi: r.value }
      : { aggiornato: null, errore: String(r.reason && r.reason.message || r.reason), parcheggi: [] };
  });
  return out;
}

// ─── Turso ──────────────────────────────────────────────────────────────────
async function turso(env, statements) {
  const base = env.TURSO_URL.replace("libsql://", "https://");
  const requests = statements.map(([sql, args]) => ({
    type: "execute",
    stmt: { sql, args: (args || []).map(a => a === null || a === undefined
      ? { type: "null" }
      : typeof a === "number"
        ? (Number.isInteger(a) ? { type: "integer", value: String(a) } : { type: "float", value: a })
        : { type: "text", value: String(a) }) },
  }));
  requests.push({ type: "close" });
  const r = await fetch(`${base}/v2/pipeline`, {
    method: "POST",
    headers: { "Authorization": `Bearer ${env.TURSO_TOKEN}`, "Content-Type": "application/json" },
    body: JSON.stringify({ requests }),
  });
  if (!r.ok) throw new Error(`Turso HTTP ${r.status}: ${(await r.text()).slice(0, 200)}`);
  return r.json();
}

export async function salvaStorico(env, live) {
  const ts = live.aggiornato.replace("T", " ").replace("Z", "");
  const stmts = [];
  for (const [citta, d] of Object.entries(live.citta)) {
    for (const p of d.parcheggi) {
      stmts.push(["INSERT INTO storico (citta, nome, liberi, totali, timestamp) VALUES (?, ?, ?, ?, ?)",
        [citta, p.nome, p.liberi, p.totali, ts]]);
      if (p.lat != null && p.lon != null) {
        stmts.push(["INSERT OR REPLACE INTO parcheggi_info (citta, nome, lat, lon, totali, aggiornato) VALUES (?, ?, ?, ?, ?, ?)",
          [citta, p.nome, p.lat, p.lon, p.totali, ts]]);
      }
    }
  }
  if (stmts.length) await turso(env, stmts);
  return stmts.length;
}

// ─── Handler ────────────────────────────────────────────────────────────────
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, OPTIONS",
};

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") return new Response(null, { headers: CORS });
    if (!url.pathname.startsWith("/api/live")) {
      return new Response("ParkPulse API — usa /api/live", { status: 404, headers: CORS });
    }
    const citta = url.searchParams.get("citta");
    if (citta && !FONTI[citta]) {
      return new Response(JSON.stringify({ errore: "città non supportata" }), {
        status: 400, headers: { ...CORS, "Content-Type": "application/json" } });
    }
    const chiave = new Request(`https://cache.parkpulse/api/live?citta=${citta || ""}`);
    const cache = caches.default;
    let resp = await cache.match(chiave);
    if (!resp) {
      const live = await leggiTutto(citta);
      resp = new Response(JSON.stringify(live), {
        headers: { ...CORS, "Content-Type": "application/json; charset=utf-8",
                   "Cache-Control": `public, max-age=${CACHE_SECONDI}` },
      });
      ctx.waitUntil(cache.put(chiave, resp.clone()));
    }
    return resp;
  },

  async scheduled(event, env, ctx) {
    const live = await leggiTutto();
    const n = await salvaStorico(env, live);
    console.log(`ParkPulse: ${n} istruzioni salvate`,
      Object.fromEntries(Object.entries(live.citta).map(([c, d]) => [c, d.parcheggi.length || d.errore])));
  },
};
