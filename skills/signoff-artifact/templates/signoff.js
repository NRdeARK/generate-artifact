/* Sign-off page: the five lens sub-tabs. The page-level tabs, language toggle and image viewer live in the shared base.js. */
(function () {
  function lensRoot() { return document.querySelector(".so-lenstabs"); }

  function select(name, focus) {
    var root = lensRoot();
    if (!root || !document.getElementById("lens-" + name)) return;
    root.querySelectorAll("[data-lens-btn]").forEach(function (b) {
      var on = b.dataset.lensBtn === name;
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
    });
    document.querySelectorAll(".so-lens").forEach(function (p) { p.classList.toggle("active", p.id === "lens-" + name); });
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest && e.target.closest("[data-lens-btn]");
    if (btn) select(btn.dataset.lensBtn, false);
  });

  document.addEventListener("keydown", function (e) {
    var btn = e.target.closest && e.target.closest("[data-lens-btn]");
    if (!btn || (e.key !== "ArrowRight" && e.key !== "ArrowLeft" && e.key !== "Home" && e.key !== "End")) return;
    var all = Array.prototype.slice.call(lensRoot().querySelectorAll("[data-lens-btn]"));
    var i = all.indexOf(btn);
    if (e.key === "ArrowRight") i = (i + 1) % all.length;
    else if (e.key === "ArrowLeft") i = (i + all.length - 1) % all.length;
    else i = e.key === "Home" ? 0 : all.length - 1;
    e.preventDefault();
    select(all[i].dataset.lensBtn, true);
  });

  function fromHash() {
    var m = /^#lens-(\w+)$/.exec(decodeURIComponent(location.hash));
    if (m) select(m[1], false);
  }
  // print shows the raw payloads: open every closed disclosure for the print job, then restore it
  var opened = [];
  window.addEventListener("beforeprint", function () {
    document.querySelectorAll("details.so-raw:not([open])").forEach(function (d) { d.open = true; opened.push(d); });
  });
  window.addEventListener("afterprint", function () {
    opened.forEach(function (d) { d.open = false; });
    opened = [];
  });

  window.addEventListener("hashchange", fromHash);
  document.addEventListener("DOMContentLoaded", function () {
    var first = document.querySelector("[data-lens-btn]");
    if (first) select(first.dataset.lensBtn, false);
    fromHash();
  });
})();
