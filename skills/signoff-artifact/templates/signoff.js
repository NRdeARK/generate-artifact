/* Sign-off page: collapsible use-case index (hover-to-peek unified overlay when collapsed, click to pin) + open collapsed disclosures for print, then restore. Tabs, language toggle and image viewer live in shared base.js. */
(function () {
  var hideTimer = null;
  document.addEventListener("mouseover", function (e) {
    var wrap = e.target.closest ? e.target.closest(".so-split.side-collapsed .so-side-wrap") : null;
    if (!wrap) return;
    clearTimeout(hideTimer);
    wrap.classList.add("peeking");
  });
  document.addEventListener("mouseout", function (e) {
    var wrap = e.target.closest ? e.target.closest(".so-split.side-collapsed .so-side-wrap") : null;
    if (!wrap || (e.relatedTarget && wrap.contains(e.relatedTarget))) return;
    clearTimeout(hideTimer);
    hideTimer = setTimeout(function () { wrap.classList.remove("peeking"); }, 220);
  });
  document.addEventListener("click", function (e) {
    var btn = e.target.closest ? e.target.closest("[data-side-toggle]") : null;
    if (btn) {
      var split = btn.closest(".so-split");
      if (!split) return;
      var wrap = btn.closest(".so-side-wrap");
      var collapsed = split.classList.toggle("side-collapsed");
      btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
      if (collapsed) {
        clearTimeout(hideTimer);
        if (wrap) wrap.classList.remove("peeking");
        btn.blur();
      }
      return;
    }
    var link = e.target.closest ? e.target.closest(".so-side-wrap .side a") : null;
    if (link) {
      var wrap = link.closest(".so-side-wrap");
      var split = link.closest(".so-split");
      if (wrap) wrap.classList.remove("peeking");
      if (split && window.matchMedia && window.matchMedia("(max-width: 760px)").matches) {
        split.classList.add("side-collapsed");
        var toggle = wrap ? wrap.querySelector("[data-side-toggle]") : null;
        if (toggle) toggle.setAttribute("aria-expanded", "false");
      }
      link.blur();
    }
  });
  var opened = [];
  window.addEventListener("beforeprint", function () {
    document.querySelectorAll("details.so-raw:not([open]), details.so-diag:not([open])").forEach(function (d) { d.open = true; opened.push(d); });
  });
  window.addEventListener("afterprint", function () {
    opened.forEach(function (d) { d.open = false; });
    opened = [];
  });
})();
