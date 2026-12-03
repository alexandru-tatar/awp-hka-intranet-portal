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

  // Meldung und Statusbox nach "Jetzt sichern" nicht bei jedem Neuladen wiederholen.
  var url = new URL(window.location.href);
  if (url.searchParams.has("notice") || url.searchParams.has("since")) {
    ["notice", "target", "since"].forEach(function (name) { url.searchParams.delete(name); });
    window.history.replaceState(null, "", url.pathname + url.search);
  }

  // Laufender Stand der App (HKA-71) aus /apps/<slug>/status: nur Text, nie HTML aus der Antwort.
  var PATTERNS = {
    tag: /^(test|prod)-[0-9]{8}-[0-9]{4}(-[0-9]{1,3})?$/,
    gebaut: /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-9]{2}$/,
    commit: /^[0-9a-f]{7,40}(-dirty)?$/
  };

  function formatBuilt(value) {
    var date = new Date(value);
    if (isNaN(date.getTime())) return value;
    var lang = document.documentElement.lang || "de";
    return date.toLocaleString(lang === "en" ? "en-GB" : "de-DE", {
      timeZone: "Europe/Berlin", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"
    });
  }

  var buildState = null;   // {data: …} oder {message: "data-missing" | "data-error"}; einmal je Seitenaufruf

  function renderBuildInfo() {
    var box = document.querySelector("[data-buildinfo]");
    if (!box || !buildState) return;
    var hint = document.querySelector("[data-build-hint]");
    var unknown = box.getAttribute("data-unknown");
    var data = buildState.data || {};
    var incomplete = false;
    Object.keys(PATTERNS).forEach(function (name) {
      var cell = box.querySelector('[data-field="' + name + '"]');
      var value = typeof data[name] === "string" && PATTERNS[name].test(data[name]) ? data[name] : null;
      if (!cell) return;
      cell.textContent = "";
      if (value === null) { incomplete = true; cell.textContent = unknown; return; }
      if (name === "gebaut") {
        var time = document.createElement("time");
        time.setAttribute("datetime", value);
        time.textContent = formatBuilt(value);
        cell.appendChild(time);
      } else if (name === "commit" && box.getAttribute("data-repo")) {
        var link = document.createElement("a");
        link.href = box.getAttribute("data-repo") + "/commit/" + value.replace(/-dirty$/, "");
        link.rel = "noopener noreferrer";
        link.textContent = value.slice(0, 12) + (/-dirty$/.test(value) ? " (dirty)" : "");
        link.title = value;
        cell.appendChild(link);
      } else {
        cell.textContent = value;
      }
    });
    if (!hint) return;
    var message = buildState.message || (incomplete ? "data-incomplete" : null);
    hint.hidden = !message;
    if (message) hint.textContent = hint.getAttribute(message) + (buildState.code ? " (HTTP " + buildState.code + ")" : "");
  }

  function loadBuildInfo() {
    var box = document.querySelector("[data-buildinfo]");
    if (!box) return;
    fetch(box.getAttribute("data-src"), {
      credentials: "same-origin", redirect: "manual", headers: { "Accept": "application/json" }
    }).then(function (response) {
      if (response.status === 404) return { message: "data-missing" };
      if (!response.ok) return { message: "data-error", code: response.status || null };
      return response.json().then(function (data) { return { data: data }; });
    }).catch(function () {
      return { message: "data-error", code: null };
    }).then(function (state) {
      buildState = state;
      renderBuildInfo();
    });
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
      if (next && body && !busy()) {
        body.replaceWith(document.importNode(next, true));
        renderBuildInfo();
      }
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
  // "Jetzt sichern": Schaltfläche zeigt sofort, dass etwas passiert (Spinner, Text aus data-busy).
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || form.getAttribute("action") !== "/_portal/status/backup") return;
    var button = form.querySelector("button[type=submit]");
    if (!button || button.disabled) return;
    window.setTimeout(function () {   // erst nach dem Absenden sperren, sonst schickt der Browser nichts
      button.disabled = true;
      button.classList.add("is-busy");
      if (button.getAttribute("data-busy")) button.textContent = button.getAttribute("data-busy");
    }, 0);
  });

  // Statusbox nach "Jetzt sichern": alle 2 Sekunden den Stand holen, bis Erfolg oder Fehler feststeht.
  // Texte kommen fertig übersetzt vom Server und landen nur als Text im DOM (nie als HTML).
  function watchBackup() {
    var box = document.querySelector("[data-backup-progress]");
    if (!box) return;
    var title = box.querySelector("[data-progress-title]");
    var detail = box.querySelector("[data-progress-detail]");
    var close = box.querySelector("[data-progress-close]");
    var started = Date.now();
    var errors = 0;
    box.setAttribute("data-live", "");

    function show(state, head, text) {
      box.setAttribute("data-state", state);
      if (head) title.textContent = head;
      if (text !== undefined && text !== null) detail.textContent = text;
    }
    function finish(state) {
      close.hidden = false;
      if (state === "done") refresh();   // Tabelle und Kennzahlen sofort auf den neuen Stand bringen
    }
    function poll() {
      fetch(box.getAttribute("data-src"), {
        credentials: "same-origin", redirect: "manual", headers: { "Accept": "application/json" }
      }).then(function (response) {
        if (!response.ok) throw new Error("status " + response.status);
        return response.json();
      }).then(function (data) {
        errors = 0;
        var state = ["waiting", "running", "done", "failed"].indexOf(data.state) >= 0 ? data.state : "waiting";
        var slow = Date.now() - started > 120000 && (state === "waiting" || state === "running");
        show(state, data.title, slow ? box.getAttribute("data-slow") : data.detail);
        if (state === "done" || state === "failed") { finish(state); return; }
        if (Date.now() - started < 15 * 60000) window.setTimeout(poll, 2000);
        else { show("lost", null, box.getAttribute("data-lost")); finish("lost"); }
      }).catch(function () {
        errors += 1;
        if (errors < 5) { window.setTimeout(poll, 3000); return; }
        show("lost", null, box.getAttribute("data-lost"));
        finish("lost");
      });
    }
    close.addEventListener("click", function () { box.remove(); });
    window.setTimeout(poll, 800);
  }

  loadBuildInfo();
  watchBackup();
  schedule();
})();
