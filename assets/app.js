/* ParkPulse — logica live del sito statico.
 *
 * Fonti dei dati live, in ordine:
 *   1. /api/live            Cloudflare Worker (tempo reale, cartella worker/)
 *   2. live.json su GitHub   ultimo snapshot salvato da GitHub Actions (fallback)
 * Se nessuna risponde si mostra "di solito a quest'ora" da /data/catalogo.json.
 */
(function () {
  "use strict";

  var LIVE_SOURCES = [
    "/api/live",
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
  function tipicoAdesso(info) {
    if (!info) return null;
    var o = oraItalia();
    var arr = o.weekend ? info.we : info.f;
    var v = arr ? arr[o.h] : null;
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
          tipico: tipicoAdesso(c)
        });
      });
      return { lista: lista, aggiornato: liveCitta.aggiornato, live: true, attesi: cat.length };
    }
    var errore = liveCitta && liveCitta.errore ? String(liveCitta.errore) : null;
    cat.forEach(function (c) {
      lista.push({ nome: c.nome, titolo: c.nome_leggibile || c.nome, slug: c.slug, liberi: null, totali: c.posti,
        occ: null, lat: c.lat, lon: c.lon, tipico: tipicoAdesso(c) });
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
    var vai = (p.lat != null && p.lon != null)
      ? '<a class="go" href="' + linkNaviga(p) + '" target="_blank" rel="noopener" data-ev="naviga_maps">Vai ›</a>' : "";
    return '<article class="park ' + lv + '"><div class="park-main"><h3>' + nome + "</h3>" +
      '<div class="park-meta">' + meta.join(" · ") + "</div>" +
      '<div class="bar" aria-hidden="true"><span style="width:' + barra + '%"></span></div>' + badge(p) +
      '</div><div class="park-side"><div class="free">' + libero + "</div>" + vai + "</div></article>";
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

  // ─── Pagina città ──────────────────────────────────────────────────────
  function paginaCitta(citta, sospesa) {
    store.set("pp_citta", citta);
    var stato = { dati: null, ordine: "liberi", filtro: "", pos: null };
    var mappa = null, livelloMarker = null;
    var elLista = $("#lista"), elStato = $("#stato"), elSommario = $("#sommario"), elAvviso = $("#avviso");

    function ordina(l) {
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

    function render() {
      var d = stato.dati;
      if (!d) return;
      if (stato.pos) d.lista.forEach(function (p) {
        p.dist = (p.lat != null && p.lon != null) ? distanzaKm(stato.pos[0], stato.pos[1], p.lat, p.lon) : null;
      });
      var f = stato.filtro.trim().toLowerCase();
      var vis = ordina(d.lista).filter(function (p) { return !f || p.titolo.toLowerCase().indexOf(f) >= 0; });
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
        if (vecchio) elAvviso.textContent = "La fonte ufficiale non si aggiorna da " +
          (min >= 120 ? Math.round(min / 60) + " ore" : min + " minuti") +
          ": i posti liberi potrebbero essere cambiati. Il confronto con \"di solito\" resta valido.";
        var lib = 0, tot = 0;
        d.lista.forEach(function (p) { lib += p.liberi || 0; tot += p.totali || 0; });
        var occ = tot ? Math.round((1 - lib / tot) * 100) : 0;
        var piuLiberi = d.lista.filter(function (p) { return p.tipico != null && p.occ != null && p.occ - p.tipico <= -10; }).length;
        elSommario.innerHTML =
          '<div class="stat"><div class="v accent">' + fmtNum(lib) + '</div><div class="l">posti liberi</div></div>' +
          '<div class="stat"><div class="v">' + occ + '%</div><div class="l">occupazione</div></div>' +
          '<div class="stat"><div class="v">' + d.lista.length +
          (d.attesi > d.lista.length ? '<small> su ' + d.attesi + "</small>" : "") +
          '</div><div class="l">' + (d.attesi > d.lista.length ? "parcheggi con dati adesso" : "parcheggi") + "</div></div>" +
          '<p class="sommario-nota' + (piuLiberi ? "" : " neutra") + '">' + (piuLiberi
            ? piuLiberi + (piuLiberi === 1 ? " parcheggio è più libero" : " parcheggi sono più liberi") + " del solito a quest'ora"
            : "Disponibilità in linea con il solito a quest'ora") + "</p>";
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
        if (d.live) {
          var lib = d.lista.reduce(function (s, p) { return s + (p.liberi || 0); }, 0);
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
  else if (pagina === "parcheggio") paginaParcheggio(body.getAttribute("data-citta"), body.getAttribute("data-nome"));

  if ("serviceWorker" in navigator && location.protocol === "https:") {
    navigator.serviceWorker.register("/sw.js").catch(function () { });
  }
})();
