/* Live-Vorschau unter „Meine Apps“: zeigt `make dev` aus dem Dev Container (http://localhost:8080) im Portal.
   Prüft alle 4 Sekunden, ob dort etwas antwortet. Läuft die App, lädt sie in den Rahmen; stoppt sie, zeigt die Seite
   die Anleitung. Auf der Live-Ansicht dazu Gerätegröße (data-device-set) und Pfad (data-preview-nav).
   Ohne JavaScript bleibt der Link „In neuem Tab öffnen“. */
(function () {
  "use strict";
  var box = document.querySelector("[data-preview]");
  if (!box) return;
  var base = box.getAttribute("data-preview");
  var target = base;
  var frame = box.querySelector("iframe");
  var status = box.querySelector("[data-preview-status]");
  var tab = box.querySelector("[data-preview-tab]");
  var state = "";
  var timer = null;

  function load() {
    if (frame) frame.setAttribute("src", target);
    if (tab) tab.setAttribute("href", target);
  }

  function show(next) {
    if (next === state) return;
    state = next;
    box.setAttribute("data-state", next);
    if (status) status.textContent = box.getAttribute("data-text-" + next) || "";
    if (next === "running" && frame && !frame.getAttribute("src")) load();
    if (next === "stopped" && frame) frame.removeAttribute("src");
  }

  function check() {
    var controller = window.AbortController ? new AbortController() : null;
    var abort = controller ? setTimeout(function () { controller.abort(); }, 3000) : null;
    // no-cors: Die Antwort bleibt unlesbar; es zählt nur, ob überhaupt etwas antwortet.
    fetch(base, { mode: "no-cors", cache: "no-store", credentials: "omit", signal: controller && controller.signal })
      .then(function () { show("running"); }, function () { show("stopped"); })
      .then(function () {
        if (abort) clearTimeout(abort);
        timer = setTimeout(check, 4000);
      });
  }

  function recheck() {
    clearTimeout(timer);
    check();
  }

  box.querySelectorAll("[data-preview-reload]").forEach(function (button) {
    button.addEventListener("click", function () {
      if (state === "running") load();
      recheck();
    });
  });

  box.querySelectorAll("[data-device-set]").forEach(function (button) {
    button.addEventListener("click", function () {
      box.setAttribute("data-device", button.getAttribute("data-device-set"));
      box.querySelectorAll("[data-device-set]").forEach(function (other) {
        other.setAttribute("aria-pressed", other === button ? "true" : "false");
      });
    });
  });

  var nav = box.querySelector("[data-preview-nav]");
  if (nav) {
    nav.addEventListener("submit", function (event) {
      event.preventDefault();
      var path = (nav.querySelector("input").value || "").trim().replace(/^\/+/, "");
      target = base + path;
      if (state === "running") load();
      recheck();
    });
  }

  document.addEventListener("visibilitychange", function () {
    clearTimeout(timer);
    if (!document.hidden) check();
  });
  show("checking");
  check();
})();
