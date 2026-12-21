"use strict";

// Colore di ogni categoria (pallino nei filtri e cerchio dei post).
// Una categoria nuova, aggiunta in rassegna.py, prende un colore di riserva.
const COLORI = {
  "Attualità": "#b4551f",
  "Politica": "#2f5d8a",
  "Mondo e geopolitica": "#2e7d6b",
  "Economia": "#8a6a14",
  "Sport": "#7a3fa0",
};
const COLORI_RISERVA = ["#5b6b7a", "#8a4f6b", "#4f7a3a", "#7a5a3a"];

// Nomi più corti per i filtri
const NOMI_FILTRI = { "Mondo e geopolitica": "Mondo" };

const TUTTE = "Tutte";
const GIORNI_PER_BLOCCO = 2;        // quanti giorni aggiungere mentre scorri
const RICARICA_DOPO_MS = 5 * 60e3;  // riaprendo l'app dopo 5 minuti, ricarica
const CHIAVE_FILTRO = "notizie.filtro";
const CHIAVE_DATI = "notizie.dati";

const stato = {
  dati: null,
  filtro: leggi(CHIAVE_FILTRO) || TUTTE,
  giorni: [],
  mostrati: 0,
  ultimoCaricamento: 0,
};

const $ = (id) => document.getElementById(id);

function leggi(chiave) {
  try { return localStorage.getItem(chiave); } catch { return null; }
}

function scrivi(chiave, valore) {
  try { localStorage.setItem(chiave, valore); } catch { /* memoria piena o privata */ }
}

// Crea un elemento. Il testo va sempre in textContent: i dati non sono mai HTML.
function el(tag, classe, testo) {
  const e = document.createElement(tag);
  if (classe) e.className = classe;
  if (testo != null) e.textContent = testo;
  return e;
}

function colore(categoria) {
  if (COLORI[categoria]) return COLORI[categoria];
  let h = 0;
  for (const c of categoria) h = (h * 31 + c.codePointAt(0)) >>> 0;
  return COLORI_RISERVA[h % COLORI_RISERVA.length];
}

// Sigla nel cerchio del post: "ANSA", "BBC", "IP" (Il Post), "GS" (Gazzetta dello Sport)
function sigla(fonte) {
  const parole = fonte.replace(/[^\p{L}\p{N}]+/gu, " ").trim().split(" ").filter(Boolean);
  const acronimo = parole.find((p) => p.length >= 2 && p.length <= 4 && /\p{Lu}/u.test(p) && p === p.toUpperCase());
  if (acronimo) return acronimo;
  const vuote = new Set(["il", "lo", "la", "i", "gli", "le", "l", "di", "del", "della", "dello", "dei", "the", "of"]);
  const piene = parole.filter((p) => !vuote.has(p.toLowerCase()));
  const scelte = (piene.length >= 2 ? piene : parole).slice(0, 2);
  return scelte.map((p) => p[0].toUpperCase()).join("") || "•";
}

function dominio(link) {
  try { return new URL(link).hostname.replace(/^www\./, ""); } catch { return ""; }
}

function linkSicuro(link) {
  return typeof link === "string" && /^https?:\/\//i.test(link) ? link : null;
}

// ---------- Date (le rassegne usano le date italiane) ----------

function giornoISO(data = new Date()) {
  return data.toLocaleDateString("sv-SE", { timeZone: "Europe/Rome" }); // 2026-12-21
}

function ieriISO() {
  return giornoISO(new Date(Date.now() - 864e5));
}

function etichettaGiorno(iso) {
  const [a, m, g] = iso.split("-").map(Number);
  const data = new Date(Date.UTC(a, m - 1, g, 12));
  const lungo = data.toLocaleDateString("it-IT", { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" });
  if (iso === giornoISO()) return `Oggi · ${lungo}`;
  if (iso === ieriISO()) return `Ieri · ${lungo}`;
  return lungo;
}

function etichettaAggiornamento(istante) {
  const d = new Date(istante);
  if (Number.isNaN(d.getTime())) return "";
  const ora = d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Rome" });
  const giorno = giornoISO(d);
  if (giorno === giornoISO()) return `Aggiornato oggi alle ${ora}`;
  if (giorno === ieriISO()) return `Aggiornato ieri alle ${ora}`;
  return `Aggiornato il ${d.toLocaleDateString("it-IT", { day: "numeric", month: "long", timeZone: "Europe/Rome" })}`;
}

// ---------- Filtri ----------

function categorieDisponibili() {
  const presenti = new Set(stato.dati.notizie.map((n) => n.categoria));
  const ordine = (stato.dati.categorie || []).filter((c) => presenti.has(c));
  const altre = [...presenti].filter((c) => !ordine.includes(c));
  return [TUTTE, ...ordine, ...altre];
}

function disegnaFiltri() {
  const nav = $("filtri");
  nav.replaceChildren();
  const categorie = categorieDisponibili();
  if (!categorie.includes(stato.filtro)) stato.filtro = TUTTE;
  for (const c of categorie) {
    const bottone = el("button", "filtro", NOMI_FILTRI[c] || c);
    bottone.type = "button";
    bottone.setAttribute("aria-pressed", String(c === stato.filtro));
    if (c !== TUTTE) {
      bottone.dataset.colore = "";
      bottone.style.setProperty("--colore", colore(c));
    }
    bottone.addEventListener("click", () => scegliFiltro(c, bottone));
    nav.append(bottone);
  }
}

function scegliFiltro(categoria, bottone) {
  if (categoria === stato.filtro) {
    window.scrollTo({ top: 0, behavior: "smooth" });
    return;
  }
  stato.filtro = categoria;
  scrivi(CHIAVE_FILTRO, categoria);
  for (const b of $("filtri").children) b.setAttribute("aria-pressed", String(b === bottone));
  bottone.scrollIntoView({ inline: "nearest", block: "nearest", behavior: "smooth" });
  window.scrollTo({ top: 0 });
  disegnaFlusso();
}

// ---------- Flusso ----------

// In "Tutte" alterna le categorie dello stesso giorno, come in un social
function alterna(lista) {
  const gruppi = new Map();
  for (const n of lista) {
    if (!gruppi.has(n.categoria)) gruppi.set(n.categoria, []);
    gruppi.get(n.categoria).push(n);
  }
  const code = [...gruppi.values()];
  const risultato = [];
  for (let i = 0; risultato.length < lista.length; i++) {
    for (const coda of code) if (i < coda.length) risultato.push(coda[i]);
  }
  return risultato;
}

function preparaGiorni() {
  const perGiorno = new Map();
  for (const n of stato.dati.notizie) {
    if (stato.filtro !== TUTTE && n.categoria !== stato.filtro) continue;
    if (!perGiorno.has(n.data)) perGiorno.set(n.data, []);
    perGiorno.get(n.data).push(n);
  }
  return [...perGiorno.keys()].sort().reverse().map((data) => ({
    data,
    notizie: stato.filtro === TUTTE ? alterna(perGiorno.get(data)) : perGiorno.get(data),
  }));
}

function freccia() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "14");
  svg.setAttribute("height", "14");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", "M7 17 17 7M9 7h8v8");
  path.setAttribute("fill", "none");
  path.setAttribute("stroke", "currentColor");
  path.setAttribute("stroke-width", "2.4");
  path.setAttribute("stroke-linecap", "round");
  path.setAttribute("stroke-linejoin", "round");
  svg.append(path);
  return svg;
}

function creaPost(n) {
  const link = linkSicuro(n.link);
  const post = el(link ? "a" : "article", "post");
  if (link) {
    post.href = link;
    post.target = "_blank";
    post.rel = "noopener noreferrer";
  }

  const fonte = (n.fonte || "").trim() || "Fonte";
  const testa = el("div", "post-testa");
  const testoSigla = sigla(fonte);
  const avatar = el("div", testoSigla.length >= 4 ? "avatar lunga" : "avatar", testoSigla);
  avatar.style.setProperty("--colore", colore(n.categoria));
  avatar.setAttribute("aria-hidden", "true");
  const chi = el("div");
  chi.append(el("div", "fonte", fonte), el("div", "meta", n.categoria));
  testa.append(avatar, chi);

  post.append(testa, el("h3", "titolo", n.titolo), el("p", "sintesi", n.sintesi));
  if (link) {
    const piede = el("div", "piede");
    piede.append(el("span", null, dominio(link)), freccia());
    post.append(piede);
  }
  return post;
}

function disegnaFlusso() {
  stato.giorni = preparaGiorni();
  stato.mostrati = 0;
  const flusso = $("flusso");
  flusso.replaceChildren();
  if (!stato.giorni.length) {
    flusso.append(el("p", "stato", "Nessuna notizia in questa categoria."));
    return;
  }
  mostraAltri();
}

function mostraAltri() {
  const flusso = $("flusso");
  const fino = Math.min(stato.mostrati + GIORNI_PER_BLOCCO, stato.giorni.length);
  for (let i = stato.mostrati; i < fino; i++) {
    const giorno = stato.giorni[i];
    const sezione = el("section");
    sezione.append(el("h2", "giorno", etichettaGiorno(giorno.data)));
    for (const n of giorno.notizie) sezione.append(creaPost(n));
    flusso.append(sezione);
  }
  stato.mostrati = fino;
  if (stato.mostrati >= stato.giorni.length) {
    flusso.append(el("p", "fine", `Hai visto tutto: qui restano le notizie degli ultimi ${stato.giorni.length} giorni.`));
  } else if (sentinellaVicina()) {
    requestAnimationFrame(mostraAltri);  // la pagina è ancora corta: aggiungi subito
  }
}

function sentinellaVicina() {
  return $("sentinella").getBoundingClientRect().top < window.innerHeight + 1200;
}

new IntersectionObserver((voci) => {
  if (voci.some((v) => v.isIntersecting) && stato.dati && stato.mostrati < stato.giorni.length) mostraAltri();
}, { rootMargin: "0px 0px 1200px 0px" }).observe($("sentinella"));

// ---------- Caricamento ----------

function mostraStato(messaggio, conRiprova) {
  const box = el("div", "stato");
  box.append(el("p", null, messaggio));
  if (conRiprova) {
    const b = el("button", null, "Riprova");
    b.type = "button";
    b.addEventListener("click", () => carica());
    box.append(b);
  }
  $("flusso").replaceChildren(box);
}

function usaDati(dati) {
  const nuovi = !stato.dati || dati.aggiornato !== stato.dati.aggiornato;
  stato.dati = dati;
  $("aggiornato").textContent = etichettaAggiornamento(dati.aggiornato);
  if (nuovi) {
    disegnaFiltri();
    disegnaFlusso();
  }
}

async function carica() {
  const bottone = $("aggiorna");
  bottone.classList.add("gira");
  if (!stato.dati) mostraStato("Caricamento delle notizie…");
  try {
    const risposta = await fetch(`notizie.json?t=${Date.now()}`, { cache: "no-store" });
    if (risposta.status === 404) throw new Error("vuoto");
    if (!risposta.ok) throw new Error(`HTTP ${risposta.status}`);
    const dati = await risposta.json();
    if (!Array.isArray(dati.notizie)) throw new Error("formato");
    stato.ultimoCaricamento = Date.now();
    scrivi(CHIAVE_DATI, JSON.stringify(dati));
    usaDati(dati);
  } catch (errore) {
    if (stato.dati) {
      $("aggiornato").textContent = `${etichettaAggiornamento(stato.dati.aggiornato)} · offline`;
    } else if (errore.message === "vuoto") {
      mostraStato("Ancora nessuna notizia: la prima rassegna arriva domattina.");
    } else {
      mostraStato("Non riesco a caricare le notizie.", true);
    }
  } finally {
    bottone.classList.remove("gira");
  }
}

$("aggiorna").addEventListener("click", () => carica());

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && Date.now() - stato.ultimoCaricamento > RICARICA_DOPO_MS) carica();
});

// Mostra subito le ultime notizie salvate sul telefono, poi cerca quelle nuove
const salvate = leggi(CHIAVE_DATI);
if (salvate) {
  try { usaDati(JSON.parse(salvate)); } catch { /* dati salvati rovinati: si ricaricano */ }
}
carica();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch(() => { /* senza offline va bene lo stesso */ });
}
