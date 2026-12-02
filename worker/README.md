# ParkPulse Worker (Cloudflare)

Fa due cose:

1. **Raccoglie i dati ogni 10 minuti** e li salva nello storico Turso. I cron di GitHub
   Actions in pratica partono solo 2–4 volte al giorno, quindi senza il Worker lo storico
   resta molto scarso.
2. **Serve i posti liberi in tempo reale** al sito su `https://parkpulse.it/api/live`
   (risposta in cache per 60 secondi).

Il piano gratuito di Cloudflare Workers basta.

## Attivazione (una volta sola, circa 10 minuti)

Ti serve un account Cloudflare. Il dominio `parkpulse.it` deve essere gestito da Cloudflare,
con il record DNS in modalità "Proxied" (nuvola arancione).

```bash
cd worker
npx wrangler login                     # apre il browser per autorizzare
npx wrangler secret put TURSO_URL      # incolla lo stesso valore del secret GitHub
npx wrangler secret put TURSO_TOKEN    # incolla lo stesso valore del secret GitHub
npx wrangler deploy
```

Verifica: apri `https://parkpulse.it/api/live`. Deve restituire un JSON con le tre città.
La pagina `https://parkpulse.it/torino/` mostrerà "Aggiornato alle HH:MM · adesso".

### Se parkpulse.it non è su Cloudflare

1. In `wrangler.toml` commenta il blocco `routes`, poi esegui `npx wrangler deploy`.
2. Copia l'indirizzo `https://parkpulse.<tuo-account>.workers.dev` restituito dal deploy.
3. Aggiungi `"https://parkpulse.<tuo-account>.workers.dev/api/live"` come primo elemento di
   `LIVE_SOURCES` in `assets/app.js`.

## Convivenza con GitHub Actions

Il workflow "Auto Update Parcheggi" resta attivo come riserva:

- se trova una lettura salvata dal Worker negli ultimi 8 minuti, non duplica lo storico;
- pubblica comunque `live.json` sul branch `live-data`, che il sito usa se `/api/live` non risponde.

## Test locale

```bash
npx wrangler dev --test-scheduled
curl "http://localhost:8787/api/live?citta=Torino"
curl "http://localhost:8787/__scheduled"   # simula il cron (scrive su Turso)
```
