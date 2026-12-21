"""
Rassegna stampa automatica
==========================
Questo script fa queste cose, in sequenza:
  1. Scarica gli ultimi articoli dai feed RSS elencati in FEEDS
  2. Li impacchetta in un testo da mandare a Claude
  3. Chiede a Claude (modello Haiku) di selezionare, raggruppare e riassumere
  4. Salva la rassegna del giorno in docs/notizie.json, il file letto dall'app
     (con lo storico degli ultimi GIORNI_STORICO giorni)
Se qualcosa va storto, o un feed smette di funzionare, manda un avviso su
Telegram con il motivo.

Le informazioni segrete (chiave API Anthropic, token e chat Telegram) NON
sono scritte qui dentro: lo script le legge dalle "variabili d'ambiente",
che su GitHub Actions vengono riempite dai Secrets.
"""

import os
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import feedparser
import requests
from anthropic import Anthropic

# ---------------------------------------------------------------------------
# 1. CONFIGURAZIONE — questa e' la parte che puoi personalizzare liberamente
# ---------------------------------------------------------------------------

# Feed RSS divisi per argomento. Puoi aggiungere, togliere o cambiare
# liberamente: basta che ogni voce sia l'indirizzo di un feed RSS valido.
# I nomi delle categorie sono anche i filtri dell'app.
FEEDS = {
    "Attualità": [
        "https://www.ansa.it/sito/ansait_rss.xml",
        # Senza la barra finale: "/feed/" viene bloccato dal sito (errore 403)
        "https://www.ilpost.it/feed",
    ],
    "Politica": [
        "https://www.ansa.it/sito/notizie/politica/politica_rss.xml",
    ],
    "Mondo e geopolitica": [
        "https://www.ansa.it/sito/notizie/mondo/mondo_rss.xml",
        "https://feeds.bbci.co.uk/news/world/rss.xml",
    ],
    "Economia": [
        "https://www.ansa.it/sito/notizie/economia/economia_rss.xml",
    ],
    "Sport": [
        # Ultime notizie Gazzetta (il vecchio rss/home.xml e' fermo al 2024)
        "https://www.gazzetta.it/dynamic-feed/rss/section/last.xml",
        "https://www.ansa.it/sito/notizie/sport/sport_rss.xml",
    ],
}

# Quanti articoli al massimo prendere da ogni singolo feed
MAX_ARTICOLI_PER_FEED = 15

# Considera solo articoli pubblicati nelle ultime N ore
FINESTRA_ORE = 24

# Quante notizie chiedere a Claude per ogni categoria
NOTIZIE_PER_CATEGORIA = 6

# La categoria "generica": una notizia che compare anche in una categoria
# piu' specifica (Politica, Mondo, Economia, Sport) viene tenuta solo li'
CATEGORIA_GENERALE = "Attualità"

# Il modello da usare: Haiku e' il piu' economico e veloce
MODELLO = "claude-haiku-5-5"

# Quanto Claude "ragiona" prima di rispondere: "low", "medium" o "high".
# Piu' alto = selezione piu' curata, ma piu' lento e un po' piu' caro.
SFORZO = "medium"

# Quanti giorni di notizie tenere nell'app
GIORNI_STORICO = 30

# Il file letto dall'app (la cartella docs/ e' il sito pubblicato)
FILE_NOTIZIE = Path(__file__).resolve().parent / "docs" / "notizie.json"

# Le date della rassegna sono quelle italiane
FUSO = ZoneInfo("Europe/Rome")

# Telegram accetta al massimo 4096 caratteri per messaggio: teniamo un margine
LIMITE_TELEGRAM = 4000

# ---------------------------------------------------------------------------
# 2. RACCOLTA — scarica i feed RSS e prepara la lista degli articoli
# ---------------------------------------------------------------------------

def raccogli_articoli():
    """Scarica tutti i feed. Restituisce il dizionario categoria -> articoli
    e la lista dei feed che non hanno dato articoli recenti."""
    limite_tempo = datetime.now(timezone.utc) - timedelta(hours=FINESTRA_ORE)
    raccolta = {}
    problemi = []

    for categoria, urls in FEEDS.items():
        articoli = []
        for url in urls:
            print(f"Scarico feed: {url}")
            feed = feedparser.parse(url)
            trovati = 0
            # feed.entries e' la lista degli articoli trovati nel feed
            for voce in feed.entries[:MAX_ARTICOLI_PER_FEED]:
                # Alcuni feed non indicano la data: in quel caso teniamo
                # comunque l'articolo (i feed contengono solo roba recente)
                pubblicato = voce.get("published_parsed") or voce.get("updated_parsed")
                if pubblicato:
                    data = datetime(*pubblicato[:6], tzinfo=timezone.utc)
                    if data < limite_tempo:
                        continue  # troppo vecchio, salta
                articoli.append({
                    "titolo": voce.get("title", "").strip(),
                    "sommario": voce.get("summary", "")[:300].strip(),
                    "link": voce.get("link", ""),
                    "fonte": feed.feed.get("title", url),
                })
                trovati += 1
            # Una riga per feed nel log: cosi' si vede subito se un feed
            # ha smesso di funzionare
            print(f"     {trovati} articoli recenti da questo feed")
            if not feed.entries:
                motivo = feed.get("bozo_exception") or f"stato HTTP {feed.get('status', '?')}"
                print(f"     ATTENZIONE: feed vuoto o irraggiungibile ({motivo})")
                problemi.append(f"{url}: vuoto o irraggiungibile ({motivo})")
            elif trovati == 0:
                print(f"     ATTENZIONE: nessun articolo delle ultime {FINESTRA_ORE} ore")
                problemi.append(f"{url}: nessun articolo delle ultime {FINESTRA_ORE} ore")
        raccolta[categoria] = articoli
        print(f"  -> {categoria}: {len(articoli)} articoli recenti")

    return togli_doppioni(raccolta), problemi


def _chiave(articolo):
    """Due articoli con lo stesso link sono lo stesso articolo.
    Se manca il link si usa il titolo."""
    return articolo["link"].strip().rstrip("/") or articolo["titolo"]


def togli_doppioni(raccolta):
    """Toglie gli articoli ripetuti (stesso link) in piu' categorie.

    Lo stesso articolo esce spesso sia nel feed principale (Attualita') sia
    in quello di sezione (es. Politica): lo teniamo solo nella categoria
    specifica. Tra due categorie specifiche resta nella prima.
    """
    chiavi_specifiche = {_chiave(a) for cat, articoli in raccolta.items()
                         if cat != CATEGORIA_GENERALE for a in articoli}
    viste = set()
    tolti = 0
    pulita = {}
    for categoria, articoli in raccolta.items():
        tenuti = []
        for a in articoli:
            chiave = _chiave(a)
            if chiave in viste or (categoria == CATEGORIA_GENERALE and chiave in chiavi_specifiche):
                tolti += 1
                continue
            viste.add(chiave)
            tenuti.append(a)
        pulita[categoria] = tenuti
    if tolti:
        print(f"Tolti {tolti} articoli doppi tra categorie: "
              + ", ".join(f"{c} {len(a)}" for c, a in pulita.items()))
    return pulita


# ---------------------------------------------------------------------------
# 3. SINTESI — manda tutto a Claude e riceve la rassegna in formato JSON
# ---------------------------------------------------------------------------

# La "forma" esatta che la risposta di Claude deve avere. Passandola all'API
# (structured outputs) Claude e' obbligato a rispettarla: ogni notizia avra'
# sempre titolo, sintesi, fonte e link, il nome della categoria sara' uno di
# quelli di FEEDS e il JSON sara' sempre valido.
SCHEMA_RASSEGNA = {
    "type": "object",
    "properties": {
        "categorie": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "nome": {"type": "string", "enum": list(FEEDS)},
                    "notizie": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "titolo": {"type": "string"},
                                "sintesi": {"type": "string"},
                                "fonte": {"type": "string"},
                                "link": {"type": "string"},
                            },
                            "required": ["titolo", "sintesi", "fonte", "link"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["nome", "notizie"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["categorie"],
    "additionalProperties": False,
}


def crea_rassegna(raccolta):
    """Chiama l'API di Claude e restituisce la rassegna come struttura dati."""
    client = Anthropic()  # legge la chiave da ANTHROPIC_API_KEY in automatico

    # Costruiamo il testo con tutti gli articoli raccolti
    blocchi = []
    for categoria, articoli in raccolta.items():
        righe = [f"## {categoria}"]
        for a in articoli:
            righe.append(f"- {a['titolo']} | {a['sommario']} | fonte: {a['fonte']} | link: {a['link']}")
        blocchi.append("\n".join(righe))
    testo_articoli = "\n\n".join(blocchi)

    prompt = f"""Sei il curatore della mia rassegna stampa mattutina personale.

Qui sotto trovi gli articoli usciti nelle ultime {FINESTRA_ORE} ore, gia' raggruppati
per categoria. Per ogni categoria:
- seleziona le {NOTIZIE_PER_CATEGORIA} notizie piu' importanti e rilevanti (o meno, se gli
  articoli non bastano: non inventare e non ripetere notizie per arrivare al numero)
- elimina i doppioni (stessa notizia coperta da testate diverse: tienine una sola)
- ogni notizia deve comparire in una sola categoria in tutta la rassegna: se una
  notizia rientra in una categoria specifica, mettila li' e non in "{CATEGORIA_GENERALE}"
- scrivi per ciascuna un titolo e una sintesi chiara di 2-3 frasi, in italiano
- come fonte scrivi solo il nome della testata (es. "ANSA", "Il Post", "BBC News",
  "La Gazzetta dello Sport"), senza sezioni o indirizzi del sito
- conserva il link originale della notizia, copiato esattamente

ARTICOLI:
{testo_articoli}"""

    print(f"Chiamo l'API di Claude ({MODELLO})...")
    risposta = client.messages.create(
        model=MODELLO,
        max_tokens=16000,
        output_config={
            "effort": SFORZO,
            "format": {"type": "json_schema", "schema": SCHEMA_RASSEGNA},
        },
        messages=[{"role": "user", "content": prompt}],
    )

    # Controllo di sicurezza: stop_reason dice PERCHE' il modello ha smesso
    # di scrivere. "end_turn" = ha finito da solo, tutto bene.
    # "max_tokens" = ha sbattuto contro il tetto e la risposta e' troncata.
    # "refusal" = i filtri di sicurezza hanno bloccato la richiesta.
    if risposta.stop_reason == "max_tokens":
        raise RuntimeError("la risposta di Claude e' stata troncata dal limite "
                           "max_tokens. Alza max_tokens nello script, oppure "
                           "riduci NOTIZIE_PER_CATEGORIA o SFORZO.")
    if risposta.stop_reason == "refusal":
        raise RuntimeError(f"Claude ha rifiutato la richiesta ({risposta.stop_details})")

    # Haiku 5.5 puo' "ragionare" prima di rispondere, quindi la risposta puo'
    # iniziare con blocchi di ragionamento: prendiamo il blocco di testo.
    testo = next(b.text for b in risposta.content if b.type == "text")
    return json.loads(testo)


def _link_valido(notizia):
    """Restituisce il link della notizia solo se e' un indirizzo web vero."""
    link = notizia.get("link", "").strip()
    return link if link.startswith(("http://", "https://")) else None


# ---------------------------------------------------------------------------
# 4. CONSEGNA — salva la rassegna nel file letto dall'app
# ---------------------------------------------------------------------------

def salva_per_app(rassegna, adesso):
    """Aggiunge le notizie di oggi a docs/notizie.json e tiene solo gli
    ultimi GIORNI_STORICO giorni. Se la rassegna di oggi c'era gia' (per
    esempio dopo un secondo lancio), viene sostituita."""
    oggi = adesso.date().isoformat()
    primo_giorno = (adesso.date() - timedelta(days=GIORNI_STORICO - 1)).isoformat()

    precedenti = []
    if FILE_NOTIZIE.exists():
        precedenti = json.loads(FILE_NOTIZIE.read_text(encoding="utf-8")).get("notizie", [])
    # Le date sono scritte come 2026-12-21: confrontarle come testo funziona
    tenute = [n for n in precedenti if primo_giorno <= n["data"] < oggi]

    nuove = []
    for cat in rassegna["categorie"]:
        for n in cat["notizie"]:
            nuove.append({
                "data": oggi,
                "categoria": cat["nome"],
                "titolo": n["titolo"].strip(),
                "sintesi": n["sintesi"].strip(),
                "fonte": n["fonte"].strip(),
                "link": _link_valido(n) or "",
            })
    if not nuove:
        raise RuntimeError("Claude non ha restituito nessuna notizia")

    dati = {
        "aggiornato": adesso.isoformat(timespec="seconds"),
        "categorie": list(FEEDS),
        "notizie": nuove + tenute,   # dalla piu' recente alla piu' vecchia
    }
    FILE_NOTIZIE.parent.mkdir(parents=True, exist_ok=True)
    FILE_NOTIZIE.write_text(json.dumps(dati, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Salvate {len(nuove)} notizie di oggi nell'app "
          f"({len(nuove) + len(tenute)} in tutto, ultimi {GIORNI_STORICO} giorni)")


# ---------------------------------------------------------------------------
# 5. AVVISI — un messaggio su Telegram quando qualcosa non va (se configurato)
# ---------------------------------------------------------------------------

def telegram_configurato():
    """True se i due segreti Telegram esistono."""
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def avvisa_su_telegram(messaggio):
    """Manda un avviso su Telegram, cosi' se la rassegna non arriva nell'app
    (o un feed smette di funzionare) sai subito perche'.
    Se i segreti Telegram non ci sono, non fa nulla."""
    if not telegram_configurato():
        return
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    # Per sicurezza, togliamo dal messaggio eventuali segreti
    for nome in ("ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN"):
        segreto = os.environ.get(nome)
        if segreto:
            messaggio = messaggio.replace(segreto, "***")
    try:
        # Testo semplice (niente HTML): l'errore puo' contenere caratteri strani
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json={
            "chat_id": os.environ["TELEGRAM_CHAT_ID"],
            "text": f"⚠️ {messaggio}"[:LIMITE_TELEGRAM],
            "disable_web_page_preview": True,
        }, timeout=30)
        if r.status_code != 200:
            print(f"Telegram ha risposto {r.status_code}: {r.text[:300]}")
    except Exception as e:
        print("Non riesco a mandare l'avviso su Telegram:", e)


# ---------------------------------------------------------------------------
# ESECUZIONE
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    adesso = datetime.now(FUSO)
    oggi = adesso.strftime("%d/%m/%Y")

    try:
        raccolta, problemi_feed = raccogli_articoli()
        totale = sum(len(v) for v in raccolta.values())
        if totale == 0:
            raise RuntimeError("nessun articolo trovato: controlla gli indirizzi dei feed")
        rassegna = crea_rassegna(raccolta)
        salva_per_app(rassegna, adesso)
    except Exception as e:
        avvisa_su_telegram(f"Rassegna del {oggi} non generata.\nMotivo: {e}")
        raise

    # La rassegna c'e', ma qualche feed non ha portato notizie: avvisiamo
    if problemi_feed:
        avvisa_su_telegram(f"Rassegna del {oggi} pronta, ma alcuni feed non funzionano:\n"
                           + "\n".join(problemi_feed))
    print("Fatto! Buona lettura.")
