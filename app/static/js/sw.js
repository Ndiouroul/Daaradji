/* Service worker DARRAJII-XAMXAM : coquille hors ligne. Ne met jamais en cache les pages privées ni les réponses
   d'API (données personnelles) : seuls les fichiers statiques et la page « hors ligne » le sont. */
var CACHE = "dx-static-v1";
var ASSETS = ["/static/css/app.css", "/static/js/app.js", "/static/img/logo.jpg", "/static/img/favicon.png", "/hors-ligne"];
self.addEventListener("install", function (e) {
  e.waitUntil(caches.open(CACHE).then(function (c) { return c.addAll(ASSETS); }).then(function () { return self.skipWaiting(); }));
});
self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (k) { return k !== CACHE; }).map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});
self.addEventListener("fetch", function (e) {
  var req = e.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.indexOf("/static/") === 0) {
    e.respondWith(caches.match(req).then(function (hit) {
      var net = fetch(req).then(function (res) {
        if (res.ok) { var copy = res.clone(); caches.open(CACHE).then(function (c) { c.put(req, copy); }); }
        return res;
      });
      return hit || net;
    }));
    return;
  }
  if (req.mode === "navigate") {
    e.respondWith(fetch(req).catch(function () { return caches.match("/hors-ligne"); }));
  }
});
