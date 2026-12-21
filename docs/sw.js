// Fa funzionare l'app anche senza rete: prima prova a scaricare la versione
// aggiornata di ogni file; se non c'e' rete usa l'ultima copia salvata.
const CACHE = "notizie-v1";
const FILE_APP = ["./", "index.html", "stile.css", "app.js", "manifest.webmanifest", "icone/icona-192.png"];

self.addEventListener("install", (evento) => {
  evento.waitUntil(caches.open(CACHE).then((c) => c.addAll(FILE_APP)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (evento) => {
  evento.waitUntil(
    caches.keys()
      .then((nomi) => Promise.all(nomi.filter((n) => n !== CACHE).map((n) => caches.delete(n))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (evento) => {
  const richiesta = evento.request;
  const url = new URL(richiesta.url);
  if (richiesta.method !== "GET" || url.origin !== self.location.origin) return;
  url.search = "";  // notizie.json?t=123 e notizie.json sono lo stesso file
  const chiave = url.href;

  evento.respondWith(
    fetch(richiesta)
      .then((risposta) => {
        if (risposta.ok) {
          const copia = risposta.clone();
          caches.open(CACHE).then((c) => c.put(chiave, copia));
        }
        return risposta;
      })
      .catch(() => caches.match(chiave).then((salvata) => salvata || caches.match("./")))
  );
});
