# Notizie

Rassegna stampa quotidiana delle principali testate, da leggere in un'app
a scorrimento: https://sherlock2796.github.io/Notizie/

## Come funziona

Ogni mattina il workflow `.github/workflows/rassegna.yml` esegue `rassegna.py`:

1. scarica gli articoli delle ultime 24 ore dai feed RSS (elenco `FEEDS` nello script);
2. chiede a Claude Haiku di scegliere e riassumere le notizie principali di ogni categoria;
3. salva la rassegna in `docs/notizie.json`, con lo storico degli ultimi 30 giorni;
4. pubblica la cartella `docs/` (l'app) su GitHub Pages.

Se qualcosa va storto, o un feed smette di funzionare, arriva un avviso su Telegram.

## L'app

- Scorri le notizie di tutti i giorni, oppure filtra per categoria con i bottoni in alto.
- Tocca una notizia per aprire l'articolo originale.
- Funziona anche senza rete, con le ultime notizie scaricate.

Per averla come un'app sull'iPhone: apri il link in **Safari**, tocca **Condividi**
e poi **Aggiungi alla schermata Home**.

## Segreti usati dal workflow

| Segreto | A cosa serve |
|---|---|
| `ANTHROPIC_API_KEY` | chiamare Claude |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | avvisi di errore (facoltativi) |
