/* ParkPulse — logica live del sito statico.
 *
 * Fonte dei dati live: live.json sul branch "live-data", aggiornato ogni 15 minuti da GitHub Actions.
 * (Se un giorno il Worker Cloudflare della cartella worker/ verrà pubblicato, il suo indirizzo
 *  .../api/live va aggiunto in testa a LIVE_SOURCES.)
 * Se nessuna risponde si mostra "di solito a quest'ora" da /data/catalogo.json.
 */
(function () {
  "use strict";

  var LIVE_SOURCES = [
    "https://raw.githubusercontent.com/fperuzzu/parcheggi-automazione/live-data/live.json"
  ];
  var VECCHIO_MIN = 40;        // oltre questa età i dati sono segnalati come non aggiornati
  var REFRESH_MS = 120000;     // aggiornamento automatico ogni 2 minuti
  var CENTRI = { Bologna: [44.4949, 11.3426], Torino: [45.0703, 7.6869], Firenze: [43.7696, 11.2558] };

  // ─── Utility ───────────────────────────────────────────────────────────
  function $(s, r) { return (r || document).querySelector(s); }
  function $$(s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  var store = {
    get: function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage non disponibile */ } }
  };
  function track(ev, params) { try { if (window.gtag) window.gtag("event", ev, params || {}); } catch (e) { } }
  function fmtNum(n) { return Number(n).toLocaleString("it-IT"); }

  function getJSON(url, ms) {
    var ctrl = window.AbortController ? new AbortController() : null;
    var t = ctrl ? setTimeout(function () { ctrl.abort(); }, ms || 7000) : null;
    return fetch(url, { cache: "no-store", signal: ctrl ? ctrl.signal : undefined })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .finally(function () { if (t) clearTimeout(t); });
  }

  function caricaLive() {
    var i = 0;
    function prova() {
      if (i >= LIVE_SOURCES.length) return Promise.resolve(null);
      var src = LIVE_SOURCES[i++];
      var url = src.indexOf("http") === 0 ? src + "?t=" + Math.floor(Date.now() / 60000) : src;
      return getJSON(url, 6000).then(function (j) {
        if (j && j.citta) { j._fonte = src; return j; }
        return prova();
      }).catch(prova);
    }
    return prova();
  }

  var _catalogo = null;
  function caricaCatalogo() {
    if (_catalogo) return Promise.resolve(_catalogo);
    return getJSON("/data/catalogo.json", 6000)
      .then(function (j) { _catalogo = j || { citta: {} }; return _catalogo; })
      .catch(function () { _catalogo = { citta: {} }; return _catalogo; });
  }

  // Giorno e ora correnti in Italia
  function oraItalia() {
    var parti = {};
    new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Rome", weekday: "short", hour: "2-digit", hour12: false })
      .formatToParts(new Date()).forEach(function (p) { parti[p.type] = p.value; });
    var h = parseInt(parti.hour, 10) % 24;
    var weekend = parti.weekday === "Sat" || parti.weekday === "Sun";
    return { h: h, weekend: weekend };
  }
  function tipicoAdesso(info, iso) {
    if (!info) return null;
    var o = oraItalia();
    var arr = o.weekend ? info.we : info.f;
    if (!arr) return null;
    var v = valoreA(arr, oraLettura(iso));
    return (v === null || v === undefined) ? null : v;
  }
  function fmtOra(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Rome" });
  }
  // "alle 21:14" se oggi, altrimenti "il 01/12 alle 21:14" (ora italiana)
  function fmtQuando(iso) {
    if (!iso) return "—";
    var giorno = function (d) { return d.toLocaleDateString("it-IT", { timeZone: "Europe/Rome", day: "2-digit", month: "2-digit" }); };
    var d = new Date(iso);
    return (giorno(d) === giorno(new Date()) ? "" : "il " + giorno(d) + " ") + "alle " + fmtOra(iso);
  }
  function fmtEta(min) {
    if (min == null) return "";
    if (min < 1) return "adesso";
    if (min < 120) return min + " min fa";
    if (min < 2880) return Math.round(min / 60) + " ore fa";
    return Math.round(min / 1440) + " giorni fa";
  }
  function minutiFa(iso) { return iso ? Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000)) : null; }
  function livello(occ) { return occ == null ? "" : occ < 60 ? "ok" : occ < 85 ? "mid" : "full"; }
  function distanzaKm(a, b, c, d) {
    var R = 6371, r = Math.PI / 180;
    var x = Math.sin((c - a) * r / 2), y = Math.sin((d - b) * r / 2);
    return 2 * R * Math.asin(Math.sqrt(x * x + Math.cos(a * r) * Math.cos(c * r) * y * y));
  }
  function fmtKm(km) { return km < 1 ? Math.round(km * 1000 / 50) * 50 + " m" : km.toFixed(1).replace(".", ",") + " km"; }
  function linkNaviga(p) {
    return "https://www.google.com/maps/dir/?api=1&destination=" + p.lat + "," + p.lon + "&travelmode=driving";
  }
  function posizione() {
    return new Promise(function (ok, ko) {
      if (!navigator.geolocation) return ko(new Error("Geolocalizzazione non disponibile"));
      navigator.geolocation.getCurrentPosition(function (p) { ok([p.coords.latitude, p.coords.longitude]); },
        ko, { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 });
    });
  }

  // Unisce dati live e catalogo (nomi leggibili, pagine, "di solito")
  function unisci(citta, live, catalogo, sospesa) {
    var cat = (catalogo.citta && catalogo.citta[citta]) || [];
    var perNome = {};
    cat.forEach(function (c) { perNome[c.nome] = c; });
    // Città sospesa: la fonte ufficiale ripete valori fermi, quindi i dati "live" non sono affidabili.
    if (sospesa) return { lista: [], aggiornato: null, live: false, sospesa: true, attesi: 0 };
    var liveCitta = live && live.citta && live.citta[citta];
    var lista = [];
    if (liveCitta && liveCitta.parcheggi && liveCitta.parcheggi.length) {
      liveCitta.parcheggi.forEach(function (p) {
        var c = perNome[p.nome] || {};
        var occ = p.totali > 0 ? Math.round((1 - p.liberi / p.totali) * 100) : null;
        lista.push({
          nome: p.nome, titolo: c.nome_leggibile || p.nome, slug: c.slug || null,
          liberi: p.liberi, totali: p.totali, occ: occ,
          lat: p.lat != null ? p.lat : c.lat, lon: p.lon != null ? p.lon : c.lon,
          tipico: tipicoAdesso(c, liveCitta.aggiornato), prof: c.f ? { f: c.f, we: c.we } : null,
          oraLive: oraLettura(liveCitta.aggiornato)
        });
      });
      return { lista: lista, aggiornato: liveCitta.aggiornato, live: true, attesi: cat.length };
    }
    var errore = liveCitta && liveCitta.errore ? String(liveCitta.errore) : null;
    cat.forEach(function (c) {
      lista.push({ nome: c.nome, titolo: c.nome_leggibile || c.nome, slug: c.slug, liberi: null, totali: c.posti,
        occ: null, lat: c.lat, lon: c.lon, tipico: tipicoAdesso(c), prof: c.f ? { f: c.f, we: c.we } : null });
    });
    return { lista: lista, aggiornato: null, live: false, errore: errore, attesi: cat.length };
  }

  function badge(p) {
    if (p.tipico == null) return "";
    if (p.occ == null) return '<span class="badge usual">Di solito a quest\'ora: ' + Math.round(p.tipico) + "% occupato</span>";
    var d = p.occ - p.tipico;
    if (d <= -10) return '<span class="badge better">Più libero del solito</span>';
    if (d >= 10) return '<span class="badge worse">Più pieno del solito</span>';
    return '<span class="badge usual">Come di solito</span>';
  }

  // ─── Preferiti (solo su questo dispositivo) ──────────────────────────────
  var prefCitta = null;
  function leggiPref(citta) {
    try { var v = JSON.parse(store.get("pp_pref_" + citta) || "[]"); return Array.isArray(v) ? v : []; } catch (e) { return []; }
  }
  function isPref(p) { return !!prefCitta && leggiPref(prefCitta).indexOf(p.titolo) >= 0; }
  function cambiaPref(citta, titolo) {
    var l = leggiPref(citta), i = l.indexOf(titolo);
    if (i >= 0) l.splice(i, 1); else l.push(titolo);
    store.set("pp_pref_" + citta, JSON.stringify(l));
    track(i >= 0 ? "preferito_rimosso" : "preferito_aggiunto", { citta: citta, parcheggio: titolo });
    return i < 0;
  }

  function cardHTML(p) {
    var lv = p.occ != null ? livello(p.occ) : livello(p.tipico);
    var nome = p.slug ? '<a href="/parcheggi/' + esc(p.slug) + '">' + esc(p.titolo) + "</a>" : esc(p.titolo);
    var meta = [];
    if (p.totali) meta.push("su " + fmtNum(p.totali) + " posti");
    if (p.occ != null) meta.push(p.occ + "% occupato");
    if (p.dist != null) meta.push(fmtKm(p.dist));
    var libero = p.liberi != null
      ? fmtNum(p.liberi) + "<small>" + (p.liberi === 1 ? "libero" : "liberi") + "</small>"
      : "—<small>non disp.</small>";
    var barra = p.occ != null ? p.occ : (p.tipico != null ? Math.round(p.tipico) : 0);
    var prof = p.prof ? p.prof[tipoOggi()] : null, adesso = p.oraLive != null ? p.oraLive : oraFrazione();
    var grafico = prof ? sparkHTML(prof, adesso, p.occ, lv) : "";
    var consiglio = "";
    if (prof) {
      var ora = Math.floor(adesso), ref = p.occ != null ? p.occ : valoreA(prof, adesso);
      var best = estremiProf(riempi(prof), Math.max(8, ora + 1), 20).min;
      if (best && ref != null && ora < 20 && best.v <= ref - 15) {
        consiglio = '<div class="consiglio">Di solito più libero verso le ' + hh(best.h) + " (" + Math.round(best.v) + "%)</div>";
      }
    }
    var vai = (p.lat != null && p.lon != null)
      ? '<a class="go" href="' + linkNaviga(p) + '" target="_blank" rel="noopener" data-ev="naviga_maps">Vai ›</a>' : "";
    var pref = isPref(p);
    var stella = prefCitta ? '<button type="button" class="fav" data-fav="' + esc(p.titolo) + '" aria-pressed="' + pref +
      '" aria-label="' + (pref ? "Togli dai preferiti " : "Aggiungi ai preferiti ") + esc(p.titolo) + '">' + (pref ? "★" : "☆") + "</button>" : "";
    return '<article class="park ' + lv + (pref ? " pref" : "") + '"><div class="park-main"><div class="park-head"><h3>' + nome + "</h3>" + stella + "</div>" +
      '<div class="park-meta">' + meta.join(" · ") + "</div>" +
      (grafico || '<div class="bar" aria-hidden="true"><span style="width:' + barra + '%"></span></div>') + badge(p) + consiglio +
      '</div><div class="park-side"><div class="free">' + libero + "</div>" + vai + "</div></article>";
  }

  // ─── Pagina shopping: i 5 parcheggi con più posti liberi adesso ─────────────
  function paginaShopping(citta) {
    var box = $("#shop-live");
    if (!box) return;
    prefCitta = null;
    Promise.all([caricaLive(), caricaCatalogo()]).then(function (r) {
      var d = unisci(citta, r[0], r[1]);
      if (!d.live || !d.lista.length) {
        box.innerHTML = '<p class="skeleton">I posti liberi non sono disponibili in questo momento: riprova tra qualche minuto.</p>';
        return;
      }
      var l = d.lista.filter(function (p) { return p.liberi != null; })
        .sort(function (a, b) { return b.liberi - a.liberi; }).slice(0, 5);
      box.innerHTML = l.map(cardHTML).join("") +
        '<p class="note">Aggiornato ' + fmtQuando(d.aggiornato) + ". I 5 parcheggi con più posti liberi adesso.</p>";
    });
  }

  // ─── Invito a tornare: app sulla schermata Home o bot Telegram ─────────────
  // Compare dalla seconda visita, una sola volta per visita; se chiuso non ricompare per 30 giorni.
  var installEvento = null;
  window.addEventListener("beforeinstallprompt", function (ev) { ev.preventDefault(); installEvento = ev; });
  window.addEventListener("appinstalled", function () { track("app_installata"); chiudiInvito(); });

  function standalone() {
    return (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) || window.navigator.standalone === true;
  }
  function chiudiInvito() { var el = $("#invito"); if (el) el.remove(); }

  function invito() {
    if (standalone()) {
      try { if (!sessionStorage.getItem("pp_app")) { sessionStorage.setItem("pp_app", "1"); track("apertura_app"); } } catch (e) { }
      return;
    }
    var nuovaVisita = false;
    try { nuovaVisita = !sessionStorage.getItem("pp_sessione"); sessionStorage.setItem("pp_sessione", "1"); } catch (e) { return; }
    var visite = (parseInt(store.get("pp_visite"), 10) || 0) + (nuovaVisita ? 1 : 0);
    store.set("pp_visite", String(visite));
    var chiuso = parseInt(store.get("pp_invito_chiuso"), 10) || 0;
    if (!nuovaVisita || visite < 2 || Date.now() - chiuso < 30 * 864e5) return;

    setTimeout(function () {   // attende l'eventuale evento di installazione del browser
      var ua = navigator.userAgent || "";
      var ios = /iPhone|iPad|iPod/.test(ua) && !/CriOS|FxiOS|EdgiOS/.test(ua);
      var tipo = installEvento ? "installa" : ios ? "ios" : "telegram";
      var testo = tipo === "installa" ? "<strong>Metti ParkPulse sulla schermata Home</strong>: i posti liberi a portata di un tocco."
        : tipo === "ios" ? "<strong>Metti ParkPulse sulla schermata Home</strong>: tocca Condividi e poi «Aggiungi alla schermata Home»."
        : "<strong>Ricevi i posti liberi su Telegram</strong>: chiedi al bot quando ti serve, senza aprire il sito.";
      var azione = tipo === "installa" ? '<button type="button" class="cta" data-azione="installa">Installa</button>'
        : tipo === "telegram" ? '<a class="cta" href="https://t.me/parkpulse_it_bot" target="_blank" rel="noopener" data-ev="telegram_click">Apri il bot</a>' : "";
      var el = document.createElement("aside");
      el.id = "invito"; el.setAttribute("role", "region"); el.setAttribute("aria-label", "Suggerimento");
      el.innerHTML = '<p>' + testo + "</p>" + azione + '<button type="button" class="chiudi" aria-label="Chiudi suggerimento">×</button>';
      document.body.appendChild(el);
      track("invito_mostrato", { tipo: tipo });
      el.addEventListener("click", function (ev) {
        var t = ev.target;
        if (t.closest(".chiudi")) {
          store.set("pp_invito_chiuso", String(Date.now())); track("invito_chiuso", { tipo: tipo }); chiudiInvito();
        } else if (t.closest("[data-azione=installa]") && installEvento) {
          installEvento.prompt();
          installEvento.userChoice.then(function (r) { track("invito_installa", { esito: r.outcome }); }).catch(function () { });
          installEvento = null; chiudiInvito();
        } else if (t.closest("a.cta")) {
          store.set("pp_invito_chiuso", String(Date.now())); chiudiInvito();
        }
      });
    }, 2500);
  }

  // ─── Mappa (Leaflet caricato solo quando serve) ────────────────────────
  var leafletPromise = null;
  function caricaLeaflet() {
    if (window.L) return Promise.resolve(window.L);
    if (leafletPromise) return leafletPromise;
    leafletPromise = new Promise(function (ok, ko) {
      var css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css";
      document.head.appendChild(css);
      var s = document.createElement("script");
      s.src = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js";
      s.onload = function () { ok(window.L); };
      s.onerror = ko;
      document.head.appendChild(s);
    });
    return leafletPromise;
  }
  var COLORI = { ok: "#0a8f63", mid: "#e0a000", full: "#c0392b", "": "#888" };

  // ─── Grafici "com'è di solito" (SVG, nessuna libreria) ─────────────────
  // prof: 24 valori di occupazione media (%) per ora, null se dati insufficienti.
  function oraFrazione(iso) {
    var parti = {};
    new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Rome", hour: "2-digit", minute: "2-digit", hour12: false })
      .formatToParts(iso ? new Date(iso) : new Date()).forEach(function (p) { parti[p.type] = p.value; });
    return (parseInt(parti.hour, 10) % 24) + parseInt(parti.minute, 10) / 60;
  }
  // Ora della lettura se è di oggi (entro 12 ore), altrimenti l'ora attuale
  function oraLettura(iso) {
    var m = minutiFa(iso);
    return (iso && m != null && m < 720) ? oraFrazione(iso) : oraFrazione();
  }
  function tipoOggi() { return oraItalia().weekend ? "we" : "f"; }
  // Riempie i buchi di 1–2 ore interpolando; i buchi più lunghi restano vuoti (linea interrotta)
  function riempi(prof) {
    var out = (prof || []).slice(0, 24);
    for (var h = 0; h < 24; h++) {
      if (out[h] != null) continue;
      var a = h - 1, b = h + 1;
      while (b < 24 && out[b] == null && b - a <= 3) b++;
      if (a >= 0 && b < 24 && out[a] != null && prof[b] != null && b - a <= 3) {
        out[h] = out[a] + (prof[b] - out[a]) * (h - a) / (b - a);
      }
    }
    return out;
  }
  function valoreA(prof, x) {   // occupazione tipica all'ora frazionaria x
    var p = riempi(prof), a = Math.floor(x) % 24, b = (a + 1) % 24, t = x - Math.floor(x);
    if (p[a] == null) return p[b];
    if (p[b] == null) return p[a];
    return p[a] + (p[b] - p[a]) * t;
  }
  function estremiProf(prof, da, a) {
    var mx = null, mn = null;
    for (var h = da; h <= a; h++) {
      var v = prof[h];
      if (v == null) continue;
      if (!mx || v > mx.v) mx = { h: h, v: v };
      if (!mn || v < mn.v) mn = { h: h, v: v };
    }
    return { max: mx, min: mn };
  }
  function hh(h) { return (h < 10 ? "0" : "") + h + ":00"; }

  // Linea e area: segmenti separati dove mancano i dati
  function percorsi(p, X, Y, base) {
    var linee = [], aree = [], seg = [];
    function chiudi() {
      if (seg.length > 1) {
        linee.push("M" + seg.join("L"));
        aree.push("M" + seg[0].split(",")[0] + "," + base + "L" + seg.join("L") + "L" + seg[seg.length - 1].split(",")[0] + "," + base + "Z");
      }
      seg = [];
    }
    for (var h = 0; h < 24; h++) {
      if (p[h] == null) { chiudi(); continue; }
      seg.push(X(h).toFixed(1) + "," + Y(p[h]).toFixed(1));
    }
    chiudi();
    return { linee: linee, aree: aree };
  }

  // Grafico piccolo (scheda parcheggio, card città): proporzioni libere, nessun testo dentro
  function sparkHTML(prof, adesso, live, lv) {
    if (!prof) return "";
    var p = riempi(prof), W = 240, H = 40;
    var X = function (h) { return h / 23 * W; }, Y = function (v) { return 3 + (1 - v / 100) * (H - 6); };
    var g = percorsi(p, X, Y, H);
    var svg = '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="none" aria-hidden="true">' +
      g.aree.map(function (d) { return '<path class="g-area" d="' + d + '"/>'; }).join("") +
      g.linee.map(function (d) { return '<path class="g-linea" vector-effect="non-scaling-stroke" d="' + d + '"/>'; }).join("") +
      (adesso != null ? '<line class="g-ora" vector-effect="non-scaling-stroke" x1="' + X(adesso) + '" x2="' + X(adesso) + '" y1="0" y2="' + H + '"/>' : "") +
      "</svg>";
    var punto = (adesso != null && live != null)
      ? '<span class="g-punto ' + (lv || "") + '" style="left:' + (adesso / 23 * 100).toFixed(1) + "%;top:" + (Y(live) / H * 100).toFixed(1) + '%"></span>' : "";
    return '<div class="spark">' + svg + punto + "</div>";
  }

  // Grafico grande con assi, etichette selettive e tooltip
  function disegnaGrafico(el, prof, o) {
    if (!el || !prof) return;
    var p = riempi(prof);
    var W = Math.max(280, el.clientWidth || 600), H = W < 520 ? 190 : 230;
    var ml = 38, mr = 14, mt = 24, mb = 26;
    var X = function (h) { return ml + h / 23 * (W - ml - mr); };
    var Y = function (v) { return mt + (1 - v / 100) * (H - mt - mb); };
    var g = percorsi(p, X, Y, Y(0));
    var s = ['<svg width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + " " + H + '">'];
    [0, 50, 100].forEach(function (v) {
      s.push('<line class="g-grid" x1="' + ml + '" x2="' + (W - mr) + '" y1="' + Y(v) + '" y2="' + Y(v) + '"/>');
      s.push('<text class="g-ax" x="' + (ml - 6) + '" y="' + (Y(v) + 4) + '" text-anchor="end">' + v + "%</text>");
    });
    [0, 6, 12, 18, 23].forEach(function (h) {
      s.push('<text class="g-ax" x="' + X(h) + '" y="' + (H - 6) + '" text-anchor="middle">' + (h === 23 ? "23" : h) + "</text>");
    });
    g.aree.forEach(function (d) { s.push('<path class="g-area" d="' + d + '"/>'); });
    g.linee.forEach(function (d) { s.push('<path class="g-linea" d="' + d + '"/>'); });
    if (o.prof2) {
      var p2 = riempi(o.prof2), g2 = percorsi(p2, X, Y, Y(0));
      g2.linee.forEach(function (d) { s.push('<path class="g-linea2" d="' + d + '"/>'); });
      // Etichette dirette a fine curva (ore 22), distanziate se troppo vicine
      var y1 = p[22] != null ? Y(p[22]) : null, y2 = p2[22] != null ? Y(p2[22]) : null;
      var ly1 = null, ly2 = null;
      if (y1 != null && y2 != null) {
        // la curva più in alto ha l'etichetta sopra, l'altra sotto; almeno 16 px tra le due righe
        var primaSopra = y1 <= y2;
        var top = Math.max(mt + 2, Math.min(y1, y2) - 6), bot = Math.max(y1, y2) + 14;
        if (bot - top < 16) bot = top + 16;
        bot = Math.min(bot, Y(0) - 2); if (bot - top < 16) top = bot - 16;
        ly1 = primaSopra ? top : bot; ly2 = primaSopra ? bot : top;
      } else { ly1 = y1 != null ? y1 - 6 : null; ly2 = y2 != null ? y2 - 6 : null; }
      if (ly1 != null) s.push('<text class="g-lab forte" x="' + (X(22) - 4) + '" y="' + ly1 + '" text-anchor="end">' + esc(o.nome1) + "</text>");
      if (ly2 != null) s.push('<text class="g-lab forte" x="' + (X(22) - 4) + '" y="' + ly2 + '" text-anchor="end">' + esc(o.nome2) + "</text>");
    }
    // Etichette selettive: punta e momento più libero nella fascia 8–21
    var ex = o.prof2 ? {} : estremiProf(p, 8, 20);
    if (ex.max) s.push('<text class="g-lab" x="' + X(ex.max.h) + '" y="' + (Y(ex.max.v) - 8) + '" text-anchor="middle">punta ' + hh(ex.max.h) + "</text>");
    if (ex.min && ex.min.h !== (ex.max && ex.max.h)) s.push('<text class="g-lab" x="' + X(ex.min.h) + '" y="' + Math.min(Y(ex.min.v) + 18, H - mb - 2) + '" text-anchor="middle">più libero ' + hh(ex.min.h) + "</text>");
    if (o.adesso != null) {
      var xa = X(Math.min(23, o.adesso));
      s.push('<line class="g-ora" x1="' + xa + '" x2="' + xa + '" y1="' + (mt - 10) + '" y2="' + Y(0) + '"/>');
      s.push('<text class="g-lab forte" x="' + xa + '" y="' + (mt - 13) + '" text-anchor="' + (xa > W - 60 ? "end" : xa < ml + 30 ? "start" : "middle") + '">' + esc(o.etichetta || "adesso") + "</text>");
      if (o.live != null) {
        s.push('<circle class="g-dot ' + (o.lv || "") + '" cx="' + xa + '" cy="' + Y(o.live) + '" r="6"/>');
      }
    }
    s.push('<line class="g-guida" x1="0" x2="0" y1="' + mt + '" y2="' + Y(0) + '" visibility="hidden"/>');
    s.push('<rect class="g-hit" x="' + ml + '" y="0" width="' + (W - ml - mr) + '" height="' + H + '"/>');
    s.push("</svg>");
    el.innerHTML = s.join("") + '<div class="g-tip" hidden></div>';
    var svg = el.querySelector("svg"), tip = el.querySelector(".g-tip"), guida = el.querySelector(".g-guida");
    function muovi(ev) {
      var r = svg.getBoundingClientRect();
      var h = Math.round((ev.clientX - r.left - ml) / (W - ml - mr) * 23);
      h = Math.max(0, Math.min(23, h));
      var v = prof[h];
      guida.setAttribute("x1", X(h)); guida.setAttribute("x2", X(h)); guida.setAttribute("visibility", "visible");
      tip.hidden = false;
      var fmt = function (x) { return x == null ? "n.d." : Math.round(x) + "%"; };
      tip.innerHTML = o.prof2
        ? "<b>" + hh(h) + "</b> · " + esc(o.nome1) + " " + fmt(v) + " · " + esc(o.nome2) + " " + fmt(o.prof2[h])
        : "<b>" + hh(h) + "</b> · " + (v == null ? "dati insufficienti" : "di solito " + Math.round(v) + "% occupato");
      var x = X(h);
      tip.style.left = Math.max(4, Math.min(W - tip.offsetWidth - 4, x - tip.offsetWidth / 2)) + "px";
    }
    function esci(ev) {   // al tocco il tooltip resta visibile finché non si tocca altrove
      if (ev && ev.pointerType && ev.pointerType !== "mouse") return;
      tip.hidden = true; guida.setAttribute("visibility", "hidden");
    }
    svg.addEventListener("pointermove", muovi);
    svg.addEventListener("pointerdown", muovi);
    svg.addEventListener("pointerleave", esci);
  }

  // Pannello "Com'è di solito": grafico + tre fatti (adesso, prossime 2 ore, momento migliore)
  function pannelloOggi(box, prof2, live, iso) {
    if (!box || !prof2) return;
    box._live = live;
    box._iso = iso;
    var tipo = box._tipo || tipoOggi();
    box._tipo = tipo;
    var prof = prof2[tipo], oggi = tipo === tipoOggi();
    var adesso = oggi ? (live != null ? oraLettura(iso) : oraFrazione()) : null;
    var etichetta = (live != null && minutiFa(iso) > 20) ? "Alle " + fmtOra(iso) : "Adesso";
    var lv = live != null ? livello(live) : "";
    var el = box.querySelector(".grafico");
    disegnaGrafico(el, prof, { adesso: adesso, live: live, lv: lv, etichetta: etichetta.toLowerCase() });
    $$(".seg-giorno button", box).forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.giorno === tipo)); });
    var fatti = [], p = riempi(prof);
    if (oggi) {
      var ora = Math.floor(adesso), tip = valoreA(prof, adesso);
      if (live != null) {
        var d = tip != null ? live - tip : null;
        fatti.push([etichetta, live + "% occupato", tip != null ? (Math.abs(d) < 5 ? "come di solito (" + Math.round(tip) + "%)" :
          (d < 0 ? "più libero" : "più pieno") + " del solito (" + Math.round(tip) + "%)") : ""]);
      } else if (tip != null) {
        fatti.push(["A quest'ora", "di solito " + Math.round(tip) + "%", "occupato"]);
      }
      var dopo = valoreA(prof, Math.min(23, adesso + 2));
      if (tip != null && dopo != null && ora < 22) {
        var delta = dopo - tip;
        fatti.push(["Prossime 2 ore", Math.abs(delta) < 5 ? "stabile" : delta > 0 ? "si riempie" : "si libera",
          "di solito " + Math.round(dopo) + "% alle " + hh(Math.min(23, ora + 2))]);
      }
      // Stessa fascia 8–21 del grafico e delle statistiche, così «momento migliore» e «più libero» coincidono
      var resto = estremiProf(p, Math.max(8, ora + 1), 20);
      if (resto.min && tip != null && ora < 20) {
        fatti.push(["Momento migliore oggi", resto.min.v < tip - 3 ? "verso le " + hh(resto.min.h) : "adesso",
          resto.min.v < tip - 3 ? "di solito " + Math.round(resto.min.v) + "% occupato" : "più tardi non migliora"]);
      }
    } else {
      var ex = estremiProf(p, 8, 20);
      if (ex.max) fatti.push(["Punta " + (tipo === "we" ? "nel weekend" : "nei feriali"), "verso le " + hh(ex.max.h), Math.round(ex.max.v) + "% occupato"]);
      if (ex.min) fatti.push(["Più libero (8–21)", "verso le " + hh(ex.min.h), Math.round(ex.min.v) + "% occupato"]);
    }
    box.querySelector(".fatti").innerHTML = fatti.map(function (f) {
      return '<div class="fatto"><div class="l">' + esc(f[0]) + '</div><div class="v">' + esc(f[1]) + '</div><div class="s">' + esc(f[2]) + "</div></div>";
    }).join("");
    if (!box._init) {
      box._init = true;
      $$(".seg-giorno button", box).forEach(function (b) {
        b.addEventListener("click", function () { box._tipo = b.dataset.giorno; pannelloOggi(box, prof2, box._live, box._iso); });
      });
      var t = null;
      window.addEventListener("resize", function () { clearTimeout(t); t = setTimeout(function () { pannelloOggi(box, prof2, box._live, box._iso); }, 150); });
    }
  }

  // ─── Pagina città ──────────────────────────────────────────────────────
  function paginaCitta(citta, sospesa) {
    store.set("pp_citta", citta);
    prefCitta = citta;
    var stato = { dati: null, ordine: "liberi", filtro: "", pos: null };
    var mappa = null, livelloMarker = null;
    var elLista = $("#lista"), elStato = $("#stato"), elSommario = $("#sommario"), elAvviso = $("#avviso");

    function ordina(l) {
      var c = ordinaBase(l), pref = leggiPref(citta);
      if (!pref.length) return c;
      // I preferiti in cima, nello stesso ordine scelto
      return c.filter(function (p) { return pref.indexOf(p.titolo) >= 0; })
        .concat(c.filter(function (p) { return pref.indexOf(p.titolo) < 0; }));
    }

    function ordinaBase(l) {
      var c = l.slice();
      if (stato.ordine === "vicino" && stato.pos) {
        c.sort(function (a, b) { return (a.dist == null ? 1e9 : a.dist) - (b.dist == null ? 1e9 : b.dist); });
      } else {
        c.sort(function (a, b) {
          if (a.liberi == null || b.liberi == null) return (a.tipico || 0) - (b.tipico || 0);
          return b.liberi - a.liberi;
        });
      }
      return c;
    }

    elLista.addEventListener("click", function (ev) {
      var b = ev.target.closest && ev.target.closest("button.fav");
      if (!b) return;
      cambiaPref(citta, b.getAttribute("data-fav"));
      render();
    });

    function render() {
      var d = stato.dati;
      if (!d) return;
      if (stato.pos) d.lista.forEach(function (p) {
        p.dist = (p.lat != null && p.lon != null) ? distanzaKm(stato.pos[0], stato.pos[1], p.lat, p.lon) : null;
      });
      var f = stato.filtro.trim().toLowerCase();
      var vis = ordina(d.lista).filter(function (p) { return !f || p.titolo.toLowerCase().indexOf(f) >= 0; });
      if (d.sospesa) {
        elLista.innerHTML = ""; elStato.innerHTML = '<span class="dot off"></span>Dati in tempo reale sospesi';
        // Mappa con le posizioni dell'anagrafica ufficiale (nessun dato live)
        aggiornaMappa($$(".anag[data-lat]").map(function (a) {
          return { titolo: a.getAttribute("data-nome"), lat: parseFloat(a.getAttribute("data-lat")),
                   lon: parseFloat(a.getAttribute("data-lon")), totali: parseInt(a.getAttribute("data-posti"), 10) || 0,
                   liberi: null, occ: null, tipico: null, slug: "" };
        }));
        return;
      }
      elLista.innerHTML = vis.length ? vis.map(cardHTML).join("")
        : '<p class="skeleton">' + (d.lista.length ? "Nessun parcheggio corrisponde alla ricerca."
          : d.sospesa ? "Nessun dato da mostrare finché la fonte ufficiale non riprenderà ad aggiornarsi."
          : "Nessun dato affidabile disponibile per " + esc(citta) + " in questo momento.") + "</p>";

      // Stato e sommario
      var min = minutiFa(d.aggiornato);
      if (d.live) {
        var vecchio = min != null && min > VECCHIO_MIN;
        elStato.innerHTML = '<span class="dot' + (vecchio ? " warn" : "") + '"></span>Aggiornato ' +
          fmtQuando(d.aggiornato) + (min != null ? " · " + fmtEta(min) : "");
        elAvviso.hidden = !vecchio;
        if (vecchio) elAvviso.textContent = "Ultimo dato ufficiale di " + fmtEta(min) +
          ": i posti liberi potrebbero essere cambiati. Il grafico qui sotto mostra com'è di solito.";
        var lib = 0, tot = 0;
        d.lista.forEach(function (p) { lib += p.liberi || 0; tot += p.totali || 0; });
        var occ = tot ? Math.round((1 - lib / tot) * 100) : 0;
        var piuLiberi = d.lista.filter(function (p) { return p.tipico != null && p.occ != null && p.occ - p.tipico <= -10; }).length;
        var conSolito = d.lista.filter(function (p) { return p.tipico != null && p.occ != null; }).length;
        elSommario.innerHTML =
          '<div class="stat"><div class="v accent">' + fmtNum(lib) + '</div><div class="l">posti liberi</div></div>' +
          '<div class="stat"><div class="v">' + occ + '%</div><div class="l">occupazione</div></div>' +
          '<div class="stat"><div class="v">' + d.lista.length +
          (d.attesi > d.lista.length ? '<small> su ' + d.attesi + "</small>" : "") +
          '</div><div class="l">' + (d.attesi > d.lista.length ? "parcheggi con dati adesso" : "parcheggi") + "</div></div>" +
          '<p class="sommario-nota' + (piuLiberi ? "" : " neutra") + '">' + (piuLiberi
            ? piuLiberi + (piuLiberi === 1 ? " parcheggio è più libero" : " parcheggi sono più liberi") + " del solito a quest'ora"
            : conSolito ? "Disponibilità in linea con il solito a quest'ora"
            : "Il confronto con il solito comparirà quando lo storico sarà sufficiente") + "</p>";
      } else if (d.sospesa) {
        elStato.innerHTML = '<span class="dot off"></span>Dati in tempo reale sospesi';
        elAvviso.hidden = true;   // l'avviso dettagliato è già nella pagina
        elSommario.innerHTML = "";
      } else {
        elStato.innerHTML = '<span class="dot off"></span>Dati in tempo reale non disponibili';
        elAvviso.hidden = false;
        elAvviso.textContent = d.errore && d.errore.indexOf("ferma") >= 0
          ? "La fonte ufficiale di " + citta + " non si aggiorna (" + d.errore + "): non mostriamo numeri che potrebbero essere sbagliati."
          : d.lista.length
            ? "Al momento la fonte ufficiale non risponde. Ti mostriamo quanto sono pieni di solito " +
              "i parcheggi a quest'ora; riprova tra qualche minuto per i posti liberi."
            : "Al momento la fonte ufficiale non fornisce dati aggiornati. Riprova più tardi.";
        elSommario.innerHTML = "";
      }
      aggiornaMappa(vis);
      var box = $("[data-grafico-citta]");
      if (box && stato.cat && stato.cat.profili) {
        var lib2 = 0, tot2 = 0;
        d.lista.forEach(function (p) { if (p.liberi != null) { lib2 += p.liberi; tot2 += p.totali || 0; } });
        pannelloOggi(box, stato.cat.profili[citta], d.live && tot2 ? Math.round((1 - lib2 / tot2) * 100) : null, d.aggiornato);
      }
    }

    function aggiornaMappa(vis) {
      if (!mappa || !window.L) return;
      livelloMarker.clearLayers();
      var pts = [];
      vis.forEach(function (p) {
        if (p.lat == null || p.lon == null) return;
        var lv = p.occ != null ? livello(p.occ) : livello(p.tipico);
        var r = p.totali ? Math.max(7, Math.min(18, Math.sqrt(p.totali) / 2)) : 8;
        var m = window.L.circleMarker([p.lat, p.lon], { radius: r, color: "#fff", weight: 2, fillColor: COLORI[lv], fillOpacity: .9 });
        m.bindPopup("<b>" + esc(p.titolo) + "</b><br>" +
          (p.liberi != null ? fmtNum(p.liberi) + " posti liberi" + (p.occ != null ? " · " + p.occ + "% occupato" : "") : "Dato live non disponibile") +
          '<br><a href="' + linkNaviga(p) + '" target="_blank" rel="noopener">Naviga ›</a>' +
          (p.slug ? ' · <a href="/parcheggi/' + esc(p.slug) + '">Orari migliori</a>' : ""));
        m.addTo(livelloMarker);
        pts.push([p.lat, p.lon]);
      });
      if (stato.pos) pts.push(stato.pos);
      if (pts.length && !mappa._ppCentrata) {
        mappa.fitBounds(pts, { padding: [24, 24], maxZoom: 15 });
        mappa._ppCentrata = true;
      }
    }

    // La mappa (Leaflet, ~150 KB) si carica solo quando serve: su desktop quando entra nello schermo,
    // su smartphone solo se l'utente tocca "Mappa".
    function initMappa() {
      var el = $("#mappa"), box = $("#box-mappa"), btn = $("#btn-mappa");
      if (!el) return;
      var avviata = false;
      var avvia = function () {
        if (avviata) return;
        avviata = true;
        caricaLeaflet().then(function (L) {
          mappa = L.map(el, { scrollWheelZoom: false }).setView(CENTRI[citta] || [44.5, 11.3], 13);
          L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 19, attribution: "&copy; OpenStreetMap"
          }).addTo(mappa);
          livelloMarker = L.layerGroup().addTo(mappa);
          if (stato.dati) render();
        }).catch(function () { el.innerHTML = '<p class="skeleton" style="padding:1rem">Mappa non disponibile.</p>'; });
      };
      if (btn && box) btn.addEventListener("click", function () {
        var aperta = box.classList.toggle("aperta");
        btn.setAttribute("aria-expanded", String(aperta));
        btn.textContent = aperta ? "Chiudi mappa" : "Mappa";
        if (aperta) {
          avvia();
          if (mappa) setTimeout(function () { mappa.invalidateSize(); }, 50);
          track("mappa_aperta", { citta: citta });
        }
      });
      if (window.matchMedia && window.matchMedia("(max-width: 899px)").matches) return;
      if ("IntersectionObserver" in window) {
        var io = new IntersectionObserver(function (es) {
          if (es.some(function (e) { return e.isIntersecting; })) { io.disconnect(); avvia(); }
        }, { rootMargin: "200px" });
        io.observe(el);
      } else { avvia(); }
    }

    function aggiorna() {
      return Promise.all([caricaLive(), caricaCatalogo()]).then(function (r) {
        stato.cat = r[1];
        stato.dati = unisci(citta, r[0], r[1], sospesa);
        render();
      });
    }

    function vicino(auto) {
      var btn = $("#btn-vicino");
      if (btn) btn.textContent = "Cerco la tua posizione…";
      posizione().then(function (pos) {
        stato.pos = pos;
        stato.ordine = "vicino";
        $$(".seg button").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.ordine === "vicino")); });
        if (btn) btn.textContent = "Ordinati per distanza";
        if (mappa) mappa._ppCentrata = false;
        render();
        if (!auto) track("vicino_a_me", { citta: citta });
      }).catch(function () {
        if (btn) btn.textContent = "Posizione non disponibile";
      });
    }

    // Eventi
    var cerca = $("#cerca");
    if (cerca) {
      var q = new URLSearchParams(location.search).get("q");
      if (q) { cerca.value = q; stato.filtro = q; }
      cerca.addEventListener("input", function () { stato.filtro = cerca.value; render(); });
    }
    $$(".seg button").forEach(function (b) {
      b.addEventListener("click", function () {
        if (b.dataset.ordine === "vicino" && !stato.pos) { vicino(false); return; }
        stato.ordine = b.dataset.ordine;
        $$(".seg button").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
        render();
      });
    });
    var bv = $("#btn-vicino");
    if (bv) bv.addEventListener("click", function () { vicino(false); });
    if (/[?&]vicino=1/.test(location.search)) vicino(true);

    initMappa();
    aggiorna();
    setInterval(function () { if (!document.hidden) aggiorna(); }, REFRESH_MS);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) aggiorna(); });
  }

  // ─── Home ──────────────────────────────────────────────────────────────
  function paginaHome() {
    var ultima = store.get("pp_citta");
    if (ultima) {
      var c = $('[data-citta-card="' + ultima + '"]');
      if (c) c.classList.add("last");
    }
    initRicercaHome();
    Promise.all([caricaLive(), caricaCatalogo()]).then(function (r) {
      var recente = null;
      $$("[data-citta-card]").forEach(function (card) {
        var citta = card.getAttribute("data-citta-card");
        var d = unisci(citta, r[0], r[1], card.hasAttribute("data-sospesa"));
        if (d.sospesa) return;   // il testo statico spiega già la sospensione
        var elFree = $("[data-free]", card), elSub = $("[data-sub]", card);
        var profC = r[1].profili && r[1].profili[citta];
        var spark = $("[data-spark]", card);
        if (d.live) {
          var lib = d.lista.reduce(function (s, p) { return s + (p.liberi || 0); }, 0);
          var totC = d.lista.reduce(function (s, p) { return s + (p.totali || 0); }, 0);
          var occC = totC ? Math.round((1 - lib / totC) * 100) : null;
          var oraC = oraLettura(d.aggiornato);
          var tipC = profC ? valoreA(profC[tipoOggi()], oraC) : null;
          if (spark && profC) spark.innerHTML = sparkHTML(profC[tipoOggi()], oraC, occC, livello(occC));
          var conf = $("[data-confronto]", card);
          if (conf && occC != null && tipC != null) {
            conf.textContent = (minutiFa(d.aggiornato) > 20 ? "Alle " + fmtOra(d.aggiornato) : "Adesso") + " " + occC +
              "% occupato · di solito " + Math.round(tipC) + "%";
            conf.className = "cc-conf " + (occC - tipC <= -5 ? "meglio" : occC - tipC >= 5 ? "peggio" : "");
          }
          elFree.textContent = fmtNum(lib);
          var m = minutiFa(d.aggiornato);
          elSub.textContent = "posti liberi in " + d.lista.length + " parcheggi · aggiornato " + fmtQuando(d.aggiornato) +
            (m > VECCHIO_MIN ? " (" + fmtEta(m) + ")" : "");
          if (m > VECCHIO_MIN) card.classList.add("vecchio");
          if (!recente || d.aggiornato > recente) recente = d.aggiornato;
        } else if (d.errore && d.errore.indexOf("ferma") >= 0) {
          elFree.textContent = "—";
          elSub.textContent = "fonte ufficiale ferma: dati non disponibili";
        } else if (d.lista.length) {
          if (spark && profC) spark.innerHTML = sparkHTML(profC[tipoOggi()], oraFrazione(), null, "");
          elFree.textContent = d.lista.length;
          elSub.textContent = "parcheggi monitorati";
        }
      });
      var t = $("#trust-agg");
      if (t && recente) t.textContent = "Posti liberi aggiornati " + fmtQuando(recente);
    });
    var b = $("#btn-vicino-home");
    if (b) b.addEventListener("click", function () {
      b.textContent = "Cerco la tua posizione…";
      posizione().then(function (pos) {
        var best = null;
        Object.keys(CENTRI).forEach(function (c) {
          var d = distanzaKm(pos[0], pos[1], CENTRI[c][0], CENTRI[c][1]);
          if (!best || d < best.d) best = { c: c, d: d };
        });
        track("vicino_a_me", { citta: best.c, da_home: true });
        if (best.d > 60) {
          b.textContent = "Sei lontano dalle città coperte";
          var nota = $("#nota-vicino");
          if (nota) nota.textContent = "La città più vicina monitorata è " + best.c + " (" + Math.round(best.d) + " km). Scegli una città qui sotto.";
          return;
        }
        location.href = "/" + best.c.toLowerCase() + "/?vicino=1";
      }).catch(function () { b.textContent = "Posizione non disponibile: scegli la città"; });
    });
  }

  // Ricerca in home: parcheggi e città dal catalogo
  function normalizza(s) {
    return String(s || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]+/g, " ").trim();
  }
  function initRicercaHome() {
    var input = $("#cerca-home"), out = $("#risultati");
    if (!input || !out) return;
    var voci = null;
    function prepara() {
      return caricaCatalogo().then(function (cat) {
        if (voci) return voci;
        voci = [];
        $$("[data-citta-card]").forEach(function (card) {
          var c = card.getAttribute("data-citta-card");
          voci.push({ t: c, sub: "Tutti i parcheggi", url: card.getAttribute("href"), k: normalizza(c) });
          ((cat.citta || {})[c] || []).forEach(function (p) {
            var nome = p.nome_leggibile || p.nome;
            voci.push({ t: nome, sub: c + " · " + fmtNum(p.posti) + " posti",
              url: p.slug ? "/parcheggi/" + p.slug : card.getAttribute("href") + "?q=" + encodeURIComponent(nome),
              k: normalizza(nome + " " + c) });
          });
        });
        return voci;
      });
    }
    function mostra() {
      var q = normalizza(input.value);
      if (!q) { out.hidden = true; out.innerHTML = ""; return; }
      prepara().then(function (v) {
        var parole = q.split(" ");
        var trovati = v.filter(function (x) { return parole.every(function (w) { return x.k.indexOf(w) >= 0; }); }).slice(0, 8);
        out.innerHTML = trovati.length ? trovati.map(function (x) {
          return '<li><a href="' + esc(x.url) + '"><b>' + esc(x.t) + "</b><span>" + esc(x.sub) + "</span></a></li>";
        }).join("") : '<li class="vuoto">Nessun parcheggio trovato. Prova con il nome della via o della città.</li>';
        out.hidden = false;
      });
    }
    input.addEventListener("input", mostra);
    input.addEventListener("focus", prepara);
    input.form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var primo = $("a", out);
      if (primo) { track("ricerca_home", { q: input.value }); location.href = primo.href; }
    });
  }

  // ─── Pagina parcheggio ─────────────────────────────────────────────────
  function paginaParcheggio(citta, nome) {
    var el = $("#live-park");
    if (!el) return;
    Promise.all([caricaLive(), caricaCatalogo()]).then(function (r) {
      var d = unisci(citta, r[0], r[1]);
      var p = d.lista.filter(function (x) { return x.nome === nome; })[0];
      var box = $("[data-grafico-parcheggio]");
      if (box && p && p.prof) pannelloOggi(box, p.prof, p.occ, d.aggiornato);
      if (!p) { el.hidden = true; return; }
      var lv = p.occ != null ? livello(p.occ) : livello(p.tipico);
      el.className = "live-park park " + lv;
      var parti = [];
      if (p.liberi != null) {
        parti.push('<div class="free">' + fmtNum(p.liberi) + "<small>posti liberi adesso</small></div>");
        parti.push("<div><b>" + p.occ + "% occupato</b> su " + fmtNum(p.totali) + " posti<br>" +
          '<span class="note">Aggiornato ' + fmtQuando(d.aggiornato) + " · " + fmtEta(minutiFa(d.aggiornato)) + "</span>" +
          (p.tipico != null ? '<br><span class="note">Di solito a quest\'ora: ' + Math.round(p.tipico) + "%</span>" : "") +
          "<div>" + badge(p) + "</div></div>");
      } else {
        parti.push("<div><b>Dato in tempo reale non disponibile.</b>" +
          (p.tipico != null ? "<br>Di solito a quest'ora è occupato al " + Math.round(p.tipico) + "%." : "") + "</div>");
      }
      el.innerHTML = parti.join("");
      el.hidden = false;
    });
  }

  // ─── Avvio ─────────────────────────────────────────────────────────────
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest && ev.target.closest("a[data-ev]");
    if (a) track(a.getAttribute("data-ev"), { link_url: a.href });
  });
  var body = document.body;
  var pagina = body.getAttribute("data-page");
  if (pagina === "citta") paginaCitta(body.getAttribute("data-citta"), body.hasAttribute("data-sospesa"));
  else if (pagina === "home") paginaHome();
  else if (pagina === "osservatorio") caricaCatalogo().then(function (cat) {
    $$("[data-confronto-citta]").forEach(function (box) {
      var pr = cat.profili && cat.profili[box.getAttribute("data-confronto-citta")];
      var el = $(".grafico", box);
      var disegna = function () { if (pr) disegnaGrafico(el, pr.f, { prof2: pr.we, nome1: "Feriali", nome2: "Weekend" }); };
      disegna();
      window.addEventListener("resize", disegna);
    });
  });
  else if (pagina === "parcheggio") paginaParcheggio(body.getAttribute("data-citta"), body.getAttribute("data-nome"));
  else if (pagina === "shopping") paginaShopping(body.getAttribute("data-citta"));

  invito();

  if ("serviceWorker" in navigator && location.protocol === "https:") {
    navigator.serviceWorker.register("/sw.js").catch(function () { });
  }
})();
