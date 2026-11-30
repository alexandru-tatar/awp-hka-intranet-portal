/* Statusseite (HKA-85): Inhalt alle 30 Sekunden neu laden, ohne die Seite neu aufzubauen.
   Ohne JavaScript bleibt die Seite vollständig nutzbar. Pausiert, solange der Tab verborgen ist, jemand im
   Inhalt fokussiert (Suche, Schaltflächen) oder ein Dialog offen ist. Abmeldung: Antwort ohne Inhalt, nichts ändert sich. */
(function () {
  "use strict";
  var root = document.querySelector("[data-monitor]");
  if (!root || !window.fetch || !window.DOMParser) return;
  var seconds = parseInt(root.getAttribute("data-refresh"), 10) || 30;
  var toggle = root.querySelector("[data-monitor-toggle]");
  var paused = false;
  var timer = null;

  // Die Meldung nach "Jetzt sichern" nicht bei jedem Neuladen wiederholen.
  var url = new URL(window.location.href);
  if (url.searchParams.has("notice")) {
    url.searchParams.delete("notice");
    window.history.replaceState(null, "", url.pathname + url.search);
  }

  function busy() {
    var body = root.querySelector("[data-monitor-body]");
    var active = document.activeElement;
    return (body && active && body.contains(active)) || document.querySelector("dialog[open]");
  }

  function schedule() {
    window.clearTimeout(timer);
    if (!paused) timer = window.setTimeout(refresh, seconds * 1000);
  }

  function refresh() {
    if (document.hidden || busy()) { schedule(); return; }
    fetch(window.location.pathname + window.location.search, {
      credentials: "same-origin", redirect: "manual", headers: { "Accept": "text/html" }
    }).then(function (response) {
      if (!response.ok) throw new Error("status " + response.status);
      return response.text();
    }).then(function (html) {
      var next = new DOMParser().parseFromString(html, "text/html").querySelector("[data-monitor-body]");
      var body = root.querySelector("[data-monitor-body]");
      if (next && body && !busy()) body.replaceWith(document.importNode(next, true));
    }).catch(function () { /* nächster Versuch beim nächsten Takt */ }).then(schedule);
  }

  if (toggle) {
    toggle.hidden = false;
    toggle.addEventListener("click", function () {
      paused = !paused;
      toggle.setAttribute("aria-pressed", paused ? "false" : "true");
      toggle.textContent = toggle.getAttribute(paused ? "data-off" : "data-on");
      if (paused) window.clearTimeout(timer); else refresh();
    });
  }
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && !paused) refresh();
  });
  schedule();
})();
