"""
Rassegna stampa automatica
==========================
Questo script fa 4 cose, in sequenza:
  1. Scarica gli ultimi articoli dai feed RSS elencati in FEEDS
  2. Li impacchetta in un testo da mandare a Claude
  3. Chiede a Claude (modello Haiku) di selezionare, raggruppare e riassumere
  4. Crea una nuova pagina su Notion con la rassegna del giorno

Le tre informazioni segrete (chiave API Anthropic, token Notion, ID della
pagina Notion) NON sono scritte qui dentro: lo script le legge dalle
"variabili d'ambiente", che su GitHub Actions vengono riempite dai Secrets.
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
        "https://www.ilpost.it/feed/",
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
        "https://www.gazzetta.it/rss/home.xml",
        "https://www.ansa.it/sito/notizie/sport/sport_rss.xml",
    ],
}

# Quanti articoli al massimo prendere da ogni singolo feed
MAX_ARTICOLI_PER_FEED = 15

# Considera solo articoli pubblicati nelle ultime N ore
FINESTRA_ORE = 24

# Quante notizie chiedere a Claude per ogni categoria
NOTIZIE_PER_CATEGORIA = 6

# Il modello da usare: Haiku e' il piu' economico e veloce
MODELLO = "claude-haiku-4-5-20251001"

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
        raccolta[categoria] = articoli
        print(f"  -> {categoria}: {len(articoli)} articoli recenti")

    return raccolta


# ---------------------------------------------------------------------------
# 3. SINTESI — manda tutto a Claude e riceve la rassegna in formato JSON
# ---------------------------------------------------------------------------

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
- seleziona le {NOTIZIE_PER_CATEGORIA} notizie piu' importanti e rilevanti
- elimina i doppioni (stessa notizia coperta da testate diverse: tienine una sola)
- scrivi per ciascuna una sintesi chiara di 2-3 frasi in italiano
- conserva il link originale della notizia

Rispondi SOLO con un oggetto JSON valido, senza testo prima o dopo e senza
blocchi di codice markdown, con questa struttura esatta:
{{"categorie": [{{"nome": "...", "notizie": [{{"titolo": "...", "sintesi": "...", "fonte": "...", "link": "..."}}]}}]}}

ARTICOLI:
{testo_articoli}"""

    print(f"Chiamo l'API di Claude ({MODELLO})...")
    risposta = client.messages.create(
        model=MODELLO,
        max_tokens=16000,
        messages=[{"role": "user", "content": prompt}],
    )

    # Controllo di sicurezza: stop_reason dice PERCHE' il modello ha smesso
    # di scrivere. "end_turn" = ha finito da solo, tutto bene.
    # "max_tokens" = ha sbattuto contro il tetto e la risposta e' troncata.
    if risposta.stop_reason == "max_tokens":
        print("ERRORE: la risposta di Claude e' stata troncata dal limite "
              "max_tokens. Alza il valore di max_tokens nello script, oppure "
              "riduci NOTIZIE_PER_CATEGORIA.")
        sys.exit(1)

    testo = risposta.content[0].text.strip()
    # Rete di sicurezza: se il modello avesse messo dei ``` li togliamo
    testo = testo.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return json.loads(testo)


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
            blocchi.append({
                "object": "block",
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [
                    {"type": "text",
                     "text": {"content": n["titolo"], "link": {"url": n["link"]} if n.get("link") else None},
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
        print("Errore da Notion:", r.status_code, r.text)
        sys.exit(1)
    print("Pagina creata:", r.json().get("url", "ok"))


# ---------------------------------------------------------------------------
# 5. CONSEGNA EXTRA — manda la rassegna anche su Telegram (se configurato)
# ---------------------------------------------------------------------------

def _escape_html(testo):
    """Telegram usa un mini-HTML: questi 3 caratteri vanno 'disinnescati'."""
    return testo.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def invia_su_telegram(rassegna):
    """Manda la rassegna in chat, un messaggio per categoria.

    Funziona solo se i due segreti Telegram esistono: se mancano, la funzione
    non fa nulla. Cosi' lo stesso script va bene sia con che senza Telegram.
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram non configurato: salto questo passaggio.")
        return

    oggi = datetime.now().strftime("%d/%m/%Y")
    url = f"https://api.telegram.org/bot{token}/sendMessage"

    # Un messaggio per categoria: cosi' restiamo sotto il limite di
    # 4096 caratteri per messaggio imposto da Telegram
    for cat in rassegna["categorie"]:
        righe = [f"📰 <b>{_escape_html(cat['nome'])}</b> — {oggi}", ""]
        for n in cat["notizie"]:
            titolo = _escape_html(n["titolo"])
            sintesi = _escape_html(n["sintesi"])
            if n.get("link"):
                righe.append(f"• <a href=\"{n['link']}\"><b>{titolo}</b></a>\n{sintesi}")
            else:
                righe.append(f"• <b>{titolo}</b>\n{sintesi}")
            righe.append("")
        testo = "\n".join(righe)[:4096]

        r = requests.post(url, json={
            "chat_id": chat_id,
            "text": testo,
            "parse_mode": "HTML",               # abilita grassetti e link
            "disable_web_page_preview": True,   # niente anteprime ingombranti
        }, timeout=30)
        if r.status_code != 200:
            print("Errore da Telegram:", r.status_code, r.text)
    print("Messaggi Telegram inviati.")


# ---------------------------------------------------------------------------
# ESECUZIONE
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    raccolta = raccogli_articoli()
    totale = sum(len(v) for v in raccolta.values())
    if totale == 0:
        print("Nessun articolo trovato: controlla gli indirizzi dei feed.")
        sys.exit(1)
    rassegna = crea_rassegna(raccolta)
    pubblica_su_notion(rassegna)
    invia_su_telegram(rassegna)
    print("Fatto! Buona lettura.")
