"""
Rassegna stampa automatica
==========================
Questo script fa queste cose, in sequenza:
  1. Scarica gli ultimi articoli dai feed RSS elencati in FEEDS
  2. Li impacchetta in un testo da mandare a Claude
  3. Chiede a Claude (modello Haiku) di selezionare, raggruppare e riassumere
  4. Crea una nuova pagina su Notion con la rassegna del giorno
  5. Manda la rassegna anche su Telegram
Se qualcosa va storto, manda un avviso su Telegram con il motivo.

Le informazioni segrete (chiave API Anthropic, token Notion, ID della
pagina Notion, token e chat Telegram) NON sono scritte qui dentro: lo script
le legge dalle "variabili d'ambiente", che su GitHub Actions vengono
riempite dai Secrets.
"""

import os
import json
import sys
from datetime import datetime, timedelta, timezone

import feedparser
import requests
from anthropic import Anthropic

# ---------------------------------------------------------------------------
# 1. CONFIGURAZIONE — questa e' la parte che puoi personalizzare liberamente
# ---------------------------------------------------------------------------

# Feed RSS divisi per argomento. Puoi aggiungere, togliere o cambiare
# liberamente: basta che ogni voce sia l'indirizzo di un feed RSS valido.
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

# Telegram accetta al massimo 4096 caratteri per messaggio: teniamo un margine
LIMITE_TELEGRAM = 4000

# ---------------------------------------------------------------------------
# 2. RACCOLTA — scarica i feed RSS e prepara la lista degli articoli
# ---------------------------------------------------------------------------

def raccogli_articoli():
    """Scarica tutti i feed e restituisce un dizionario categoria -> articoli."""
    limite_tempo = datetime.now(timezone.utc) - timedelta(hours=FINESTRA_ORE)
    raccolta = {}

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
        raccolta[categoria] = articoli
        print(f"  -> {categoria}: {len(articoli)} articoli recenti")

    return togli_doppioni(raccolta)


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
# sempre titolo, sintesi, fonte e link, e il JSON sara' sempre valido.
SCHEMA_RASSEGNA = {
    "type": "object",
    "properties": {
        "categorie": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "nome": {"type": "string"},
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
- indica la fonte e conserva il link originale della notizia, copiato esattamente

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
# 4. CONSEGNA — crea la pagina su Notion con la rassegna
# ---------------------------------------------------------------------------

def pubblica_su_notion(rassegna):
    """Crea una nuova pagina Notion figlia della pagina indicata nei Secrets."""
    token = os.environ["NOTION_TOKEN"]
    pagina_madre = os.environ["NOTION_PARENT_PAGE_ID"]

    oggi = datetime.now().strftime("%d/%m/%Y")

    # Notion vuole il contenuto come lista di "blocchi" (titoli, paragrafi...)
    blocchi = []
    for cat in rassegna["categorie"]:
        # Un titolo di sezione per la categoria
        blocchi.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {"rich_text": [{"type": "text", "text": {"content": cat["nome"]}}]},
        })
        for n in cat["notizie"]:
            # Un punto elenco per notizia: titolo in grassetto (cliccabile)
            # seguito dalla sintesi
            link = _link_valido(n)
            blocchi.append({
                "object": "block",
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [
                    {"type": "text",
                     "text": {"content": n["titolo"], "link": {"url": link} if link else None},
                     "annotations": {"bold": True}},
                    {"type": "text", "text": {"content": f" — {n['sintesi']} ({n.get('fonte', '')})"}},
                ]},
            })

    corpo = {
        "parent": {"page_id": pagina_madre},
        "icon": {"type": "emoji", "emoji": "📰"},
        "properties": {
            "title": {"title": [{"type": "text", "text": {"content": f"Rassegna stampa — {oggi}"}}]},
        },
        "children": blocchi[:100],  # Notion accetta max 100 blocchi per richiesta
    }

    print("Creo la pagina su Notion...")
    r = requests.post(
        "https://api.notion.com/v1/pages",
        headers={
            "Authorization": f"Bearer {token}",
            "Notion-Version": "2022-06-28",
            "Content-Type": "application/json",
        },
        json=corpo,
        timeout=30,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Notion ha risposto {r.status_code}: {r.text[:300]}")
    print("Pagina creata:", r.json().get("url", "ok"))


# ---------------------------------------------------------------------------
# 5. CONSEGNA EXTRA — manda la rassegna anche su Telegram (se configurato)
# ---------------------------------------------------------------------------

def _escape_html(testo, virgolette=False):
    """Telegram usa un mini-HTML: questi caratteri vanno 'disinnescati'.
    Dentro un link (href) vanno disinnescate anche le virgolette."""
    testo = testo.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if virgolette:
        testo = testo.replace('"', "&quot;")
    return testo


def telegram_configurato():
    """True se i due segreti Telegram esistono."""
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def _invia_messaggio_telegram(testo, html=True):
    """Manda un singolo messaggio in chat. Se Telegram risponde con un errore,
    solleva un'eccezione con il motivo."""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    dati = {
        "chat_id": os.environ["TELEGRAM_CHAT_ID"],
        "text": testo,
        "disable_web_page_preview": True,   # niente anteprime ingombranti
    }
    if html:
        dati["parse_mode"] = "HTML"         # abilita grassetti e link
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=dati, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"Telegram ha risposto {r.status_code}: {r.text[:300]}")


def _messaggi_categoria(cat, oggi):
    """Prepara i messaggi di una categoria. Di solito e' uno solo; se le
    notizie superano il limite di Telegram vengono divise su piu' messaggi,
    senza mai tagliare una notizia (o un link) a meta'."""
    intestazione = f"📰 <b>{_escape_html(cat['nome'])}</b> — {oggi}\n\n"
    messaggi = []
    testo = intestazione
    for n in cat["notizie"]:
        titolo = _escape_html(n["titolo"])
        sintesi = _escape_html(n["sintesi"])
        link = _link_valido(n)
        if link:
            voce = f"• <a href=\"{_escape_html(link, virgolette=True)}\"><b>{titolo}</b></a>\n{sintesi}\n\n"
        else:
            voce = f"• <b>{titolo}</b>\n{sintesi}\n\n"
        # Se questa notizia non ci sta piu', chiudiamo il messaggio e ne
        # iniziamo un altro
        if len(testo) + len(voce) > LIMITE_TELEGRAM and testo != intestazione:
            messaggi.append(testo.rstrip())
            testo = intestazione
        testo += voce
    messaggi.append(testo.rstrip())
    return messaggi


def invia_su_telegram(rassegna):
    """Manda la rassegna in chat, un messaggio per categoria.

    Funziona solo se i due segreti Telegram esistono: se mancano, la funzione
    non fa nulla. Cosi' lo stesso script va bene sia con che senza Telegram.
    """
    if not telegram_configurato():
        print("Telegram non configurato: salto questo passaggio.")
        return

    oggi = datetime.now().strftime("%d/%m/%Y")

    # Proviamo a mandare tutti i messaggi anche se uno fallisce, e alla fine
    # segnaliamo l'errore
    errori = []
    for cat in rassegna["categorie"]:
        for testo in _messaggi_categoria(cat, oggi):
            try:
                _invia_messaggio_telegram(testo)
            except Exception as e:
                print("Errore da Telegram:", e)
                errori.append(str(e))
    if errori:
        raise RuntimeError(f"{len(errori)} messaggi non inviati. Primo errore: {errori[0]}")
    print("Messaggi Telegram inviati.")


def avvisa_su_telegram(messaggio):
    """Manda un avviso su Telegram quando qualcosa va storto, cosi' se la
    rassegna non arriva sai subito perche'."""
    if not telegram_configurato():
        return
    # Per sicurezza, togliamo dal messaggio eventuali segreti
    for nome in ("ANTHROPIC_API_KEY", "NOTION_TOKEN", "TELEGRAM_BOT_TOKEN"):
        segreto = os.environ.get(nome)
        if segreto:
            messaggio = messaggio.replace(segreto, "***")
    try:
        # Testo semplice (niente HTML): l'errore puo' contenere caratteri strani
        _invia_messaggio_telegram(f"⚠️ {messaggio}"[:LIMITE_TELEGRAM], html=False)
    except Exception as e:
        print("Non riesco a mandare l'avviso su Telegram:", e)


# ---------------------------------------------------------------------------
# ESECUZIONE
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    oggi = datetime.now().strftime("%d/%m/%Y")

    try:
        raccolta = raccogli_articoli()
        totale = sum(len(v) for v in raccolta.values())
        if totale == 0:
            raise RuntimeError("nessun articolo trovato: controlla gli indirizzi dei feed")
        rassegna = crea_rassegna(raccolta)
    except Exception as e:
        avvisa_su_telegram(f"Rassegna del {oggi} non generata.\nMotivo: {e}")
        raise

    # Notion e Telegram sono indipendenti: se uno dei due fallisce,
    # l'altro parte lo stesso
    errori = []
    for nome, consegna in (("Notion", pubblica_su_notion), ("Telegram", invia_su_telegram)):
        try:
            consegna(rassegna)
        except Exception as e:
            print(f"Errore nella consegna su {nome}: {e}")
            errori.append(f"{nome}: {e}")

    if errori:
        avvisa_su_telegram(f"Rassegna del {oggi}: problemi nella consegna.\n" + "\n".join(errori))
        sys.exit(1)
    print("Fatto! Buona lettura.")
