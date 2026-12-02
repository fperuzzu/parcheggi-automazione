# ParkPulse Worker (Cloudflare)

Fa due cose:

1. **Raccoglie i dati ogni 10 minuti** e li salva nello storico Turso. I cron di GitHub
   Actions in pratica partono solo 2–4 volte al giorno, quindi senza il Worker lo storico
   resta molto scarso.
2. **Serve i posti liberi in tempo reale** al sito su `https://parkpulse.it/api/live`
   (risposta in cache per 60 secondi).

Il piano gratuito di Cloudflare Workers basta.

## Attivazione senza terminale (consigliata)

1. Cloudflare → My Profile → **API Tokens** → *Create Token* → modello **Edit Cloudflare Workers**.
   Se `parkpulse.it` è nel tuo account Cloudflare, nelle *Zone Resources* includi la zona `parkpulse.it`.
2. Copia l'**Account ID** (home dell'account Cloudflare, colonna di destra o URL `dash.cloudflare.com/<account-id>`).
3. GitHub → repository → Settings → Secrets and variables → **Actions** → *New repository secret*:
   `CLOUDFLARE_API_TOKEN` e `CLOUDFLARE_ACCOUNT_ID`.
4. GitHub → **Actions** → *Pubblica Worker Cloudflare* → **Run workflow**.

Il workflow pubblica il Worker (con i secret Turso già presenti), prova la route su
`parkpulse.it/api/*` e, se il dominio non è su Cloudflare, usa solo `workers.dev`. Poi aggiunge
l'indirizzo `workers.dev` alle fonti live del sito e scrive l'esito nel riepilogo dell'esecuzione.

## Attivazione da terminale (alternativa)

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

### `/api/live` restituisce "Page not found · GitHub Pages"

Significa che il traffico di parkpulse.it va direttamente a GitHub e non passa da
Cloudflare, quindi la route del Worker non viene mai usata. Si risolve in due passi:

1. Cloudflare → parkpulse.it → **DNS**: sui record di `parkpulse.it` (i 4 record A
   `185.199.108–111.153` e/o il CNAME `www`) attiva il **Proxy** (nuvola arancione).
2. Cloudflare → parkpulse.it → **SSL/TLS** → modalità **Full**. Con la modalità
   "Flexible" il sito va in loop di redirect, perché GitHub Pages forza HTTPS.

Se il dominio non compare tra i siti del tuo account Cloudflare, i DNS sono gestiti
altrove: usa la soluzione qui sotto.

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
