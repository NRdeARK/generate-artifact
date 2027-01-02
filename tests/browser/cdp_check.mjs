#!/usr/bin/env node
// Real-browser checks over the Chrome DevTools Protocol (no npm packages; Node 22+ has a global WebSocket).
//   node cdp_check.mjs --browser <edge-or-chrome.exe> --pages <dir with index.html> --shots <screenshot dir> [--standalone <dir with signoff.html, skill-eval.html>]
// Prints one line: RESULT:{"<check>": {"ok": true|false, "detail": "..."}, ..., "_shots": [paths]}
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, v, i, all) => (v.startsWith("--") ? [...acc, [v.slice(2), all[i + 1]]] : acc), []));
const { browser, pages, shots, standalone } = args;
if (!browser || !pages || !shots) { console.error("usage: --browser <exe> --pages <dir> --shots <dir> [--standalone <dir>]"); process.exit(2); }
fs.mkdirSync(shots, { recursive: true });

const PAGES = ["intent", "tab1", "tab2", "tab3", "tab4", "tab5"];
const results = {};
const shotPaths = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const record = (name, ok, detail = "") => { results[name] = { ok: !!ok, detail: String(detail) }; };

// ---------------------------------------------------------------- browser + protocol
const userDir = fs.mkdtempSync(path.join(os.tmpdir(), "cdp-profile-"));
const proc = spawn(browser, ["--headless=new", "--disable-gpu", "--no-first-run", "--disable-renderer-backgrounding", "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows", "--no-default-browser-check", "--remote-debugging-port=0",
  `--user-data-dir=${userDir}`, "about:blank"], { stdio: "ignore" });
const watchdog = setTimeout(() => {
  console.error("cdp_check timed out");
  record("harness.error", false, "global watchdog: the run took longer than 240s");
  results._shots = shotPaths;
  console.log("RESULT:" + JSON.stringify(results));  // partial results still tell which checks passed
  cleanup(3);
}, 240000);

function cleanup(code) {
  clearTimeout(watchdog);
  try { proc.kill(); } catch { /* already gone */ }
  setTimeout(() => { try { fs.rmSync(userDir, { recursive: true, force: true }); } catch { /* profile still locked */ } process.exit(code); }, 400);
}

let port = null;
for (let i = 0; i < 100 && !port; i++) {
  try { port = fs.readFileSync(path.join(userDir, "DevToolsActivePort"), "utf8").split("\n")[0]; } catch { await sleep(150); }
}
if (!port) { console.error("browser did not expose a DevTools port"); cleanup(2); await sleep(1000); }
const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const ws = new WebSocket(targets.find((t) => t.type === "page").webSocketDebuggerUrl);
await new Promise((resolve) => ws.addEventListener("open", resolve));

let nextId = 1;
const pending = new Map();
const waiters = [];
ws.addEventListener("message", (event) => {
  const msg = JSON.parse(event.data);
  if (msg.id && pending.has(msg.id)) {
    const { resolve, reject } = pending.get(msg.id);
    pending.delete(msg.id);
    msg.error ? reject(new Error(`${msg.error.message}`)) : resolve(msg.result);
  } else if (msg.method) {
    waiters.filter((w) => w.method === msg.method).forEach((w) => w.resolve(msg.params));
  }
});
const send = (method, params = {}, timeoutMs = 30000) => new Promise((resolve, reject) => {
  const id = nextId++;
  const timer = setTimeout(() => { pending.delete(id); reject(new Error(`no answer to ${method} within ${timeoutMs / 1000}s`)); }, timeoutMs);
  pending.set(id, { resolve: (v) => { clearTimeout(timer); resolve(v); }, reject: (e) => { clearTimeout(timer); reject(e); } });
  ws.send(JSON.stringify({ id, method, params }));
});
const waitEvent = (method, ms = 20000) => new Promise((resolve, reject) => {
  const waiter = { method, resolve };
  waiters.push(waiter);
  setTimeout(() => reject(new Error(`timeout waiting for ${method}`)), ms);
});
const ev = async (expression) => {
  const { result, exceptionDetails } = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
};

await send("Page.enable");
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1300, height: 1000 };
let CW = 1300;
let CURRENT = { kind: "desktop", size: null };  // emulated device width in CSS px (innerWidth is unreliable once content overflows on mobile)
// Touch events are only acknowledged once the renderer has produced a frame after a resize or capture; asking for two animation frames forces that.
const frames = async () => {
  try { await send("Page.bringToFront", {}, 3000); } catch { /* not fatal */ }
  try { await send("Runtime.evaluate", { expression: "new Promise((r) => { const t = setTimeout(() => r(false), 1500); requestAnimationFrame(() => requestAnimationFrame(() => { clearTimeout(t); r(true); })); })", awaitPromise: true, returnByValue: true }, 6000); } catch { /* frames may not tick: continue */ }
};
let touchOn = null;
async function emulate(kind, size = PHONE) {
  CURRENT = { kind, size };
  CW = kind === "phone" ? size.width : DESKTOP.width;
  const phone = kind === "phone";
  await send("Emulation.setDeviceMetricsOverride", phone ? { ...size, deviceScaleFactor: 3, mobile: true } : { ...DESKTOP, deviceScaleFactor: 1, mobile: false });
  if (touchOn !== phone) {  // toggling touch emulation while touches are in flight stalls the input pipeline: only change it when the mode really changes
    await send("Emulation.setTouchEmulationEnabled", phone ? { enabled: true, maxTouchPoints: 5 } : { enabled: false });
    touchOn = phone;
  }
  await frames();
}

// Opens index.html#<page>. Per-tab checks query through act(), the active tab section; the header, footer and
// viewer dialog live outside the sections and are queried on document.
async function goto(page, { lang } = {}) {
  const blank = waitEvent("Page.loadEventFired");  // a fragment-only change would not fire a load event, so go through about:blank
  await send("Page.navigate", { url: "about:blank" });
  await blank;
  const loaded = waitEvent("Page.loadEventFired");
  await send("Page.navigate", { url: pathToFileURL(path.join(pages, "index.html")).href + "#" + page });
  await loaded;
  await ev(`window.act = () => document.querySelector(".tab-section.active")`);
  if (lang) await ev(`document.documentElement.lang = ${JSON.stringify(lang)}`);
  await ev("document.fonts.ready.then(() => true)");
  await frames();
  await sleep(300);
}

async function gotoFile(filePath, { hash = "", lang } = {}) {
  const blank = waitEvent("Page.loadEventFired");
  await send("Page.navigate", { url: "about:blank" });
  await blank;
  const loaded = waitEvent("Page.loadEventFired");
  await send("Page.navigate", { url: pathToFileURL(filePath).href + hash });
  await loaded;
  if (lang) await ev(`document.documentElement.lang = ${JSON.stringify(lang)}`);
  await ev("document.fonts.ready.then(() => true)");
  await frames();
  await sleep(250);
}

async function screenshot(name, selector = null) {
  const file = path.join(shots, `${name}.png`);
  let clip;
  if (selector) {
    const r = await ev(`(() => { const e = act().querySelector(${JSON.stringify(selector)}); const b = e.getBoundingClientRect(); return { x: 0, y: b.y + scrollY, w: ${CW}, h: b.height }; })()`);
    clip = { x: r.x, y: r.y, width: r.w, height: Math.min(r.h, 6000), scale: 1 };
  } else {
    const metrics = await send("Page.getLayoutMetrics");
    clip = { x: 0, y: 0, width: Math.min(metrics.cssContentSize.width, CW), height: Math.min(metrics.cssContentSize.height, 6000), scale: 1 };
  }
  const { data } = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true, clip });
  fs.writeFileSync(file, Buffer.from(data, "base64"));
  shotPaths.push(path.resolve(file));
  await emulate(CURRENT.kind, CURRENT.size || PHONE);  // a beyond-viewport capture leaves the viewport resized: restore the emulation
  await frames();
  await sleep(300);
  return file;
}

// ---------------------------------------------------------------- page probes (run inside the page)
const overflowJs = () => `(() => {
  const vw = ${CW}, bad = [];
  document.querySelectorAll("body *").forEach((el) => {
    const r = el.getBoundingClientRect();
    if (!r.width || r.right <= vw + 1 || el.closest("svg")) return;
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const o = getComputedStyle(p).overflowX;
      if (o === "auto" || o === "scroll" || o === "hidden") return;
    }
    bad.push(el.tagName + "." + String(el.className).slice(0, 30) + " right=" + Math.round(r.right));
  });
  return { sw: document.documentElement.scrollWidth, vw, bad: bad.slice(0, 6) };
})()`;

const VIEWER = `(() => {
  const v = document.getElementById("viewer");
  const parse = (t) => { const m = /translate\\(([-\\d.e]+)px,\\s*([-\\d.e]+)px\\)\\s*scale\\(([-\\d.e]+)\\)/.exec(t); return m ? { x: +m[1], y: +m[2], s: +m[3] } : null; };
  const imgs = [...v.querySelectorAll(".viewer-img")];
  const pane = (i) => { const r = v.querySelectorAll(".viewer-pane")[i].getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height, hidden: v.querySelectorAll(".viewer-pane")[i].hidden }; };
  return { open: !v.hidden, p0: parse(imgs[0].style.transform), p1: parse(imgs[1].style.transform), pane0: pane(0), pane1: pane(1),
    zoom: document.querySelector("[data-viewer=sync-zoom]").getAttribute("aria-pressed"), pan: document.querySelector("[data-viewer=sync-pan]").getAttribute("aria-pressed"),
    layout: v.querySelector(".viewer-panes").dataset.layout };
})()`;

// The viewer dialog and its buttons sit outside the tab sections; everything else is inside the active one.
const CHROME_SELECTOR = /^(#viewer|\[data-viewer)/;
const rectOf = (selector, scroll = true) => ev(`(() => { const e = (${CHROME_SELECTOR.test(selector)} ? document : act()).querySelector(${JSON.stringify(selector)}); ${scroll ? "e.scrollIntoView({ block: 'center' });" : ""}
  const r = e.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height, left: r.x, top: r.y }; })()`);

// ---------------------------------------------------------------- touch helpers (Input.dispatchTouchEvent)
// A touch event is acknowledged by the renderer; right after a big screenshot it can stall, so cancel and retry instead of hanging the run.
async function touch(type, points) {
  const params = { type, touchPoints: points.map((p, i) => ({ x: p.x, y: p.y, id: p.id ?? i + 1 })) };
  for (let attempt = 0; attempt < 3; attempt++) {
    try { return await send("Input.dispatchTouchEvent", params, 6000); } catch (error) {
      if (attempt === 2) throw error;
      try { await send("Input.dispatchTouchEvent", { type: "touchCancel", touchPoints: [] }, 3000); } catch { /* ignore */ }
      await sleep(500);
    }
  }
}
async function tapOnce(x, y) { await touch("touchStart", [{ x, y }]); await sleep(50); await touch("touchEnd", []); await sleep(250); }
async function dragOnce(x, y, dx, dy, steps = 8) {
  await touch("touchStart", [{ x, y }]);
  for (let i = 1; i <= steps; i++) { await touch("touchMove", [{ x: x + (dx * i) / steps, y: y + (dy * i) / steps }]); await sleep(20); }
  await touch("touchEnd", []);
  await sleep(200);
}
async function pinchOnce(cx, cy, from, to, steps = 8) {
  const pts = (d) => [{ x: cx - d / 2, y: cy, id: 1 }, { x: cx + d / 2, y: cy, id: 2 }];
  await touch("touchStart", pts(from));
  for (let i = 1; i <= steps; i++) { await touch("touchMove", pts(from + ((to - from) * i) / steps)); await sleep(20); }
  await touch("touchEnd", []);
  await sleep(200);
}
// a whole gesture is retried once from a clean state if the browser dropped or stalled part of it
async function gesture(run) {
  for (let attempt = 0; ; attempt++) {
    try { return await run(); } catch (error) {
      try { await send("Input.dispatchTouchEvent", { type: "touchCancel", touchPoints: [] }, 3000); } catch { /* nothing to cancel */ }
      await frames();
      if (attempt === 1) throw error;
    }
  }
}
const tap = (x, y) => gesture(() => tapOnce(x, y));
const drag = (x, y, dx, dy, steps) => gesture(() => dragOnce(x, y, dx, dy, steps));
const pinch = (cx, cy, from, to, steps) => gesture(() => pinchOnce(cx, cy, from, to, steps));
const near = (a, b, tol = 1.5) => Math.abs(a - b) <= tol;
const stepProbe = (uc) => `(() => { const root = document.getElementById(${JSON.stringify(uc)}); const svg = root.querySelector("svg[data-reflow]");
  const stroke = (sel) => { const el = svg.querySelector(sel); return el ? getComputedStyle(el).stroke : null; };
  const legend = root.querySelector(".seq-legend");
  const added = [...svg.querySelectorAll('g[data-change="added"]')], changed = [...svg.querySelectorAll('g[data-change="changed"]')];
  const glyphs = (list, sign) => list.every((g) => [...g.querySelectorAll("text")].some((t) => t.textContent === sign && parseFloat(t.getAttribute("font-size")) >= 11));
  return { addedStroke: added[0] && getComputedStyle(added[0].querySelector("line, path")).stroke, changedStroke: changed[0] && getComputedStyle(changed[0].querySelector("line, path")).stroke,
    neutralStroke: stroke('g[data-step="6"] line'), nAdded: added.length, nChanged: changed.length,
    addedGlyphs: glyphs(added, "+"), changedGlyphs: glyphs(changed, "~"),
    legendText: legend ? legend.innerText.replace(/\\s+/g, " ").trim() : null, legendBottom: legend ? legend.getBoundingClientRect().bottom : null, svgTop: svg.getBoundingClientRect().top,
    legendRight: legend ? Math.max(...[...legend.children].map((c) => c.getBoundingClientRect().right)) : null, cardRight: root.querySelector(".card").getBoundingClientRect().right }; })()`;
const headerTop = () => ev(`document.querySelector(".top").getBoundingClientRect().top`);
const scrollPage = async (y) => { await ev(`window.scrollTo(0, ${y})`); await sleep(550); };


async function main() {
  // ============================================================ (0) one page, hash routing
  const routeState = () => ev(`(() => ({ hash: location.hash, active: [...document.querySelectorAll(".tab-section.active")].map((s) => s.dataset.tab),
    current: [...document.querySelectorAll("a.tab[aria-current=page]")].map((a) => a.dataset.tab), sections: document.querySelectorAll(".tab-section").length }))()`);
  await goto("tab3");
  let r = await routeState();
  record("routing.hash_on_load_opens_that_tab", r.sections === 6 && r.active.join() === "tab3" && r.current.join() === "tab3", JSON.stringify(r));
  await ev(`document.querySelector('a.tab[data-tab="tab2"]').click()`);
  await sleep(300);
  r = await routeState();
  record("routing.click_switches_tab_and_updates_hash", r.hash === "#tab2" && r.active.join() === "tab2" && r.current.join() === "tab2", JSON.stringify(r));
  await ev("history.back()");
  await sleep(300);
  r = await routeState();
  record("routing.back_returns_to_previous_tab", r.hash === "#tab3" && r.active.join() === "tab3", JSON.stringify(r));
  await ev("history.forward()");
  await sleep(300);
  r = await routeState();
  record("routing.forward_returns_to_next_tab", r.hash === "#tab2" && r.active.join() === "tab2", JSON.stringify(r));
  await goto("UC-02");
  r = await routeState();
  const inView = await ev(`(() => { const b = document.getElementById("UC-02").getBoundingClientRect(); return b.top < innerHeight && b.bottom > 0; })()`);
  record("routing.id_hash_opens_the_tab_that_holds_it", r.active.join() === "tab4" && inView, JSON.stringify({ ...r, inView }));
  await goto("tab4");
  const ids = await ev(`(() => { const seen = new Map(); document.querySelectorAll("[id]").forEach((e) => seen.set(e.id, (seen.get(e.id) || 0) + 1)); return [...seen].filter(([, n]) => n > 1).map(([id]) => id); })()`);
  record("routing.no_duplicate_ids_in_document", ids.length === 0, ids.join(", ") || "none");

  // ============================================================ (1) phone layout, all six pages
  await emulate("phone");
  for (const page of PAGES) {
    await goto(page);
    const o = await ev(overflowJs());
    record(`phone.no_horizontal_overflow.${page}`, o.sw === o.vw && o.bad.length === 0, `scrollWidth ${o.sw} vs viewport ${o.vw}; offenders: ${o.bad.join(" | ") || "none"}`);
    await screenshot(`phone-${page}`);
  }
  // the real-device scenario: a 360px-wide Android phone; the page must be exactly as wide as the screen
  await emulate("phone", { width: 360, height: 800 });
  for (const page of PAGES) {
    await goto(page);
    const o = await ev(overflowJs());
    record(`phone360.no_horizontal_overflow.${page}`, o.sw === o.vw && o.bad.length === 0, `scrollWidth ${o.sw} vs viewport ${o.vw}; offenders: ${o.bad.join(" | ") || "none"}`);
    if (page === "tab1") await screenshot("phone360-tab1");
  }
  await emulate("phone");
  await goto("tab5");
  const nav = await ev(`(() => { const n = document.querySelector(".nav"); return { ox: getComputedStyle(n).overflowX, sw: n.scrollWidth, cw: n.clientWidth }; })()`);
  record("phone.tab_bar_scrolls_sideways", (nav.ox === "auto" || nav.ox === "scroll") && nav.sw > nav.cw, `overflow-x ${nav.ox}, scrollWidth ${nav.sw} > clientWidth ${nav.cw}`);
  for (const page of ["tab3", "tab4"]) {
    await goto(page);
    const s = await ev(`(() => { const a = act().querySelector(".side").getBoundingClientRect(), m = act().querySelector(".main-col").getBoundingClientRect(); return { aBottom: a.bottom, mTop: m.top, aw: a.width, vw: ${CW} }; })()`);
    record(`phone.side_index_stacks_on_top.${page}`, s.aBottom <= s.mTop + 1 && s.aw >= s.vw - 40 && s.aw <= s.vw, `side bottom ${s.aBottom.toFixed(1)} <= content top ${s.mTop.toFixed(1)}, side width ${s.aw.toFixed(1)}`);
  }
  for (const page of ["tab1", "tab5"]) {
    await goto(page);
    const p = await ev(`(() => [...act().querySelectorAll(".ba-cols")].filter((c) => !c.hidden).map((c) => { const [a, b] = [...c.querySelectorAll(":scope > .pair-side")].map((e) => e.getBoundingClientRect()); return { stacked: Math.abs(a.left - b.left) < 2 && b.top >= a.bottom - 1, aw: a.width, vw: ${CW} }; }))()`);
    record(`phone.pairs_stacked.${page}`, p.length > 0 && p.every((x) => x.stacked && x.aw <= x.vw), `${p.length} pair(s): ${JSON.stringify(p)}`);
  }
  for (const page of ["tab1", "tab4", "tab5"]) {
    await goto(page);
    const t = await ev(`(() => { const tables = [...act().querySelectorAll("table")]; const wraps = [...new Set(tables.map((t) => t.closest(".table-wrap")))].filter(Boolean);
      return { tables: tables.length, wrapped: tables.every((t) => t.closest(".table-wrap")), auto: wraps.every((w) => getComputedStyle(w).overflowX === "auto"), scrolls: wraps.filter((w) => w.scrollWidth > w.clientWidth).length
    }; })()`);
    // every table lives in a scroll box, and the wide ones (flipped tables, CRUD) really scroll inside it
    record(`phone.tables_scroll_in_their_box.${page}`, t.tables > 0 && t.wrapped && t.auto && t.scrolls > 0, JSON.stringify(t));
  }

  // ---- flipped tables: default on phones, swipe one item at a time, toggle to cards and back (remembered)
  const OPEN_DETAILS = `act().querySelectorAll("details").forEach((d) => { d.open = true; })`;
  const FLIP_STATE = `(() => { const set = act().querySelector(".tblset"); const vis = (e) => !!e.offsetParent;
    return { flip: vis(set.querySelector(".tbl-flip")), cards: vis(set.querySelector(".item-cards")), toggle: vis(set.querySelector(".view-toggle")),
      flipPressed: set.querySelector("[data-table-view=flip]").getAttribute("aria-pressed"), cardsPressed: set.querySelector("[data-table-view=cards]").getAttribute("aria-pressed"),
      saved: localStorage.getItem("ga-table-view"), view: document.documentElement.dataset.tableView }; })()`;
  await ev("localStorage.removeItem('ga-table-view')");
  for (const page of ["tab1", "tab4", "tab5"]) {
    await goto(page);
    await ev(OPEN_DETAILS);
    const f = await ev(FLIP_STATE);
    record(`phone.flipped_is_default.${page}`, f.flip && !f.cards && f.toggle && f.flipPressed === "true" && f.cardsPressed === "false" && f.view === "flip", JSON.stringify(f));
  }
  await goto("tab1");
  const flipHead = await ev(`[...act().querySelector(".tblset").querySelectorAll(".tbl-flip th[scope=col]")].map((h) => h.innerText.replace(/\\s+/g, " ").trim())`);
  const flipRows = await ev(`[...act().querySelector(".tblset").querySelectorAll(".tbl-flip th[scope=row]")].map((h) => h.innerText.trim().toLowerCase())`);
  record("phone.flip_header_is_item_name_and_rows_are_tier_description_traced", flipHead[0] === "UC-01 · View project status" && flipHead[2] === "UC-03 · Weekly report"
    && JSON.stringify(flipRows) === JSON.stringify(["tier", "description", "traced from"]), JSON.stringify({ flipHead, flipRows }));
  await screenshot("flip-phone-tab1");
  const scroller = await rectOf(".flip-scroll");
  const geometry = await ev(`(() => { const s = act().querySelector(".flip-scroll"); const td = s.querySelector("td"); const th = s.querySelector("th"); return { item: td.getBoundingClientRect().width, left: s.getBoundingClientRect().left, thLeft: th.getBoundingClientRect().left, label: th.getBoundingClientRect().width, view: s.clientWidth, cols: s.querySelectorAll("tr:nth-child(2) td").length, sw: s.scrollWidth, ox: getComputedStyle(s).overflowX, snap: getComputedStyle(s).scrollSnapType, prog: (s.scrollLeft = 150, s.scrollLeft) }; })()`);
  await ev(`act().querySelector(".flip-scroll").scrollLeft = 0`);
  const swipe = async (dx) => { await drag(scroller.x + 60, scroller.y, dx, 0, 12); await sleep(500); };
  const scrollLeft = () => ev(`act().querySelector(".flip-scroll").scrollLeft`);
  await swipe(-150);
  const first = await scrollLeft();
  await swipe(-150);
  const second = await scrollLeft();
  const stuck = await ev(`(() => { const s = act().querySelector(".flip-scroll"); return { th: s.querySelector("th").getBoundingClientRect().left - s.getBoundingClientRect().left, scrolled: s.parentElement.classList.contains("scrolled") }; })()`);
  record("phone.flip_swipe_scrolls_one_item_at_a_time", geometry.cols === 3 && near(first, geometry.item, 8) && near(second, geometry.sw - geometry.view, 3) && second > first + 50 && geometry.item < geometry.view + 1,
    `item width ${geometry.item.toFixed(1)}px, scrollLeft after swipe 1 = ${first.toFixed(1)} (one item), after swipe 2 = ${second.toFixed(1)} (end, max ${geometry.sw - geometry.view}), items ${geometry.cols}, visible ${geometry.view}`);
  record("phone.flip_label_column_stays_sticky_and_hint_fades", stuck.th <= 0.5 && stuck.th >= -2.5 && stuck.scrolled && near(geometry.thLeft - geometry.left, 0, 1.5), JSON.stringify({ ...stuck, geometry }));
  await screenshot("flip-phone-tab1-after-swipe", ".tblset");
  // pixel check: nothing may show through left of / under the sticky label column
  async function stripIsClean(selector) {
    const g = await ev(`(() => { const box = act().querySelector(${JSON.stringify(selector)}); box.scrollIntoView({ block: "center" });
      const b = box.getBoundingClientRect(); const th = box.querySelector("th[scope=row]"); const t = th.getBoundingClientRect();
      const rows = [...box.querySelectorAll("th[scope=row]")].map((r) => { const q = r.getBoundingClientRect(); return [q.top - b.top + 6, q.bottom - b.top - 6]; });
      const hits = rows.map(([ra, rb]) => document.elementsFromPoint(b.left + 0.4, b.top + (ra + rb) / 2).slice(0, 3).map((e) => e.tagName + "." + String(e.className).slice(0, 20) + (e.tagName === "TD" || e.tagName === "TH" ? "@" + Math.round(e.getBoundingClientRect().left - b.left) + "-" + Math.round(e.getBoundingClientRect().right - b.left) : "")));
      return { hits, left: b.left, top: b.top + scrollY, height: b.height, thLeft: t.left, bg: getComputedStyle(th).backgroundColor, rows, pad: parseFloat(getComputedStyle(th).paddingLeft) }; })()`);
    const width = Math.max(4, g.pad - 2);  // from the scroll box edge up to the label text
    const { data } = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true, clip: { x: g.left, y: g.top, width, height: g.height, scale: 1 } });  // the device scale factor (3) already applies
    await emulate(CURRENT.kind, CURRENT.size || PHONE);
    return await ev(`new Promise((resolve) => { const img = new Image(); img.onload = () => { const c = document.createElement("canvas"); c.width = img.width; c.height = img.height; const x = c.getContext("2d"); x.drawImage(img, 0, 0);
      const want = ${JSON.stringify(g.bg)}.match(/\\d+/g).map(Number); let bad = 0, total = 0, sample = null; const perRow = []; let ri = -1;
      for (const [a, b] of ${JSON.stringify(g.rows)}) { ri++; perRow[ri] = 0; for (let y = Math.round(a * 3); y < Math.round(b * 3); y++) { const px = x.getImageData(0, y, img.width, 1).data;
        for (let i = 0; i < px.length; i += 4) { total++; if (Math.abs(px[i] - want[0]) > 2 || Math.abs(px[i + 1] - want[1]) > 2 || Math.abs(px[i + 2] - want[2]) > 2) { bad++; perRow[ri]++; if (!sample) sample = { x: i / 4, y, rgb: [px[i], px[i + 1], px[i + 2]] }; } } } }
      resolve({ bad, total, perRow, sample, hits: ${JSON.stringify(g.hits)}, stripCssWidth: ${width}, thLeftOffset: ${g.thLeft - g.left}, bg: ${JSON.stringify(g.bg)} }); }; img.src = "data:image/png;base64,${data}"; })`);
  }
  const clean1 = await stripIsClean(".flip-scroll");
  record("phone.flip_label_strip_is_clean_after_swipe_tab1", clean1.total > 100 && clean1.bad === 0 && clean1.thLeftOffset <= 0.5, JSON.stringify(clean1));
  await goto("tab4");
  await screenshot("flip-phone-tab4-before-swipe", ".tblset");
  const t4 = await rectOf(".flip-scroll");
  await drag(t4.x + 60, t4.y, -150, 0, 12);
  await sleep(500);
  const clean4 = await stripIsClean(".flip-scroll");
  record("phone.flip_label_strip_is_clean_after_swipe_tab4", clean4.total > 100 && clean4.bad === 0 && clean4.thLeftOffset <= 0.5, JSON.stringify(clean4));
  await screenshot("flip-phone-tab4-after-swipe", ".tblset");
  await goto("tab1");
  const cards = await rectOf("button[data-table-view=cards]");
  await tap(cards.x, cards.y);
  let t = await ev(FLIP_STATE);
  record("phone.flip_toggle_to_cards", !t.flip && t.cards && t.cardsPressed === "true" && t.flipPressed === "false" && t.saved === "cards", JSON.stringify(t));
  const card = await ev(`(() => { const c = act().querySelector(".tblset .item-cards .item-card"); const head = c.querySelector(".item-head"); const foot = c.querySelector(".item-foot");
    return { head: head.innerText.replace(/\\s+/g, " ").trim(), labels: [...c.querySelectorAll(".item-label")].length, foot: foot.innerText.replace(/\\s+/g, " ").trim(), cardText: c.innerText.toUpperCase(),
      badgeRight: (() => { const b = c.querySelector(".item-badge").getBoundingClientRect(), h = head.getBoundingClientRect(); return h.right - b.right < 4; })() }; })()`);
  record("phone.item_card_is_compact_name_badge_body_footer", card.head.startsWith("UC-01 · View project status") && card.head.includes("Main") && card.labels === 0 && /(^| )(ID|TIER|DETAILS)( |$)/.test(card.cardText) === false
    && card.foot === "From: Outcome O1 · Open in Tab 4 →" && card.badgeRight, JSON.stringify(card));
  await screenshot("cards-phone-tab1");
  await goto("tab1");
  t = await ev(FLIP_STATE);
  record("phone.cards_choice_is_remembered_after_reload", !t.flip && t.cards && t.cardsPressed === "true", JSON.stringify(t));
  const flipBtn = await rectOf("button[data-table-view=flip]");
  await tap(flipBtn.x, flipBtn.y);
  await goto("tab4");
  t = await ev(FLIP_STATE);
  record("phone.flip_choice_is_global_and_back_to_flipped", t.flip && !t.cards && t.flipPressed === "true" && t.saved === "flip", JSON.stringify(t));
  await goto("tab5");
  await ev(OPEN_DETAILS);
  await screenshot("flip-phone-tab5-dictionary", ".dictionary");


  // ---- top bar hides while scrolling down and returns on scrolling up (real touch scrolling)
  await goto("tab4");
  const phoneTop0 = await headerTop();
  await drag(CW / 2, 700, 0, -380, 14);
  await sleep(600);
  const phoneHidden = await headerTop();
  record("phone.header_shown_at_top", near(phoneTop0, 0, 0.5), `top=${phoneTop0}`);
  record("phone.header_hides_on_touch_scroll_down", phoneHidden < -20, `top after scrolling down=${phoneHidden}, --header-h=${await ev("getComputedStyle(document.documentElement).getPropertyValue('--header-h').trim()")}`);
  await drag(CW / 2, 300, 0, 160, 10);
  await sleep(600);
  const phoneShown = await headerTop();
  record("phone.header_shows_on_touch_scroll_up", near(phoneShown, 0, 0.5), `top after scrolling up=${phoneShown}`);
  await drag(CW / 2, 700, 0, -380, 14);
  await sleep(600);
  await ev(`document.querySelector(".nav a").focus()`);
  await sleep(450);
  const phoneFocus = await headerTop();
  record("phone.header_shows_with_keyboard_focus", near(phoneFocus, 0, 0.5), `top with focus inside the bar=${phoneFocus}`);
  await ev("document.activeElement.blur()");


  // ---- UC sequence diagrams: arrows this UC adds / changes (phone)
  await goto("tab4");
  const pseq = await ev(stepProbe("UC-02"));
  record("phone.seq_changes_coloured_tagged_with_legend_that_fits", pseq.addedStroke === "rgb(31, 111, 168)" && pseq.changedStroke === "rgb(184, 120, 0)" && pseq.addedGlyphs && pseq.changedGlyphs
    && /Added in this use case/.test(pseq.legendText) && pseq.legendBottom <= pseq.svgTop + 1 && pseq.legendRight <= pseq.cardRight + 1, JSON.stringify(pseq));
  await screenshot("seq-changes-phone-tab4", "#UC-02 .card");

  // ---- CRUD matrix: same flipped treatment, pixel-clean sticky label column, cards on toggle
  await goto("tab1");
  await ev("localStorage.removeItem('ga-table-view')");
  await goto("tab1");
  const crud = await ev(`(() => { const set = act().querySelector(".tblset-crud-table"); const vis = (e) => !!e.offsetParent;
    return { flip: vis(set.querySelector(".tbl-flip")), cards: vis(set.querySelector(".item-cards")), normalHidden: !vis(set.querySelector(".tbl-normal")),
      heads: [...set.querySelectorAll(".tbl-flip th[scope=col]")].map((h) => h.innerText.replace(/\\s+/g, " ").trim()),
      rows: [...set.querySelectorAll(".tbl-flip th[scope=row]")].map((h) => h.innerText.trim().toLowerCase()), toggle: vis(set.querySelector(".view-toggle")) }; })()`);
  record("phone.crud_flipped_by_default_with_entity_columns", crud.flip && !crud.cards && crud.normalHidden && crud.toggle && crud.heads.join("|").startsWith("Projects DB C4 L2|Status update|Weekly report")
    && JSON.stringify(crud.rows) === JSON.stringify(["create", "read", "update", "delete"]), JSON.stringify(crud));
  await ev(`document.querySelector(".top").style.visibility = "hidden"`);
  await screenshot("flip-phone-tab1-crud", ".tblset-crud-table");
  await ev(`document.querySelector(".top").style.visibility = ""`);
  await ev(`document.documentElement.style.scrollBehavior = "auto"; window.scrollTo(0, act().querySelector(".tblset-crud-table").getBoundingClientRect().top + scrollY - 200)`);
  await sleep(700);
  await ev(`document.documentElement.style.scrollBehavior = "auto"; window.scrollTo(0, act().querySelector(".tblset-crud-table").getBoundingClientRect().top + scrollY - 200)`);
  await sleep(700);
  const crudScroller = await rectOf(".tblset-crud-table .flip-scroll", false);
  await drag(crudScroller.x + 60, crudScroller.y, -230, 0, 14);
  await sleep(500);
  const crudScrolled = await ev(`act().querySelector(".tblset-crud-table .flip-scroll").scrollLeft`);
  await ev(`document.querySelector(".top").style.visibility = "hidden"`);  // the pixel check looks at the table, not at the sticky bar sliding over it
  await sleep(250);
  const crudClean = await stripIsClean(".tblset-crud-table .flip-scroll");
  record("phone.crud_flip_swipe_moves_and_label_strip_is_pixel_clean", crudScrolled > 100 && crudClean.total > 100 && crudClean.bad === 0 && crudClean.thLeftOffset <= 0.5, JSON.stringify({ crudScrolled, geom: await ev(`(() => { const s = act().querySelector(".tblset-crud-table .flip-scroll"); const td = s.querySelector("td"); return { sw: s.scrollWidth, cw: s.clientWidth, item: td && td.getBoundingClientRect().width }; })()`), ...crudClean }));
  await screenshot("flip-phone-tab1-crud-after-swipe", ".tblset-crud-table");
  await ev(`document.querySelector(".top").style.visibility = ""`);
  const crudCardsBtn = await rectOf(".tblset-crud-table button[data-table-view=cards]");
  await tap(crudCardsBtn.x, crudCardsBtn.y);
  const crudCards = await ev(`(() => { const set = act().querySelector(".tblset-crud-table"); const vis = (e) => !!e.offsetParent; const card = set.querySelector(".item-card");
    return { cards: vis(set.querySelector(".item-cards")), flip: vis(set.querySelector(".tbl-flip")), head: card.querySelector(".item-head").innerText.replace(/\\s+/g, " ").trim(),
      lines: [...card.querySelectorAll(".item-line")].map((l) => l.innerText.replace(/\\s+/g, " ").trim()) }; })()`);
  record("phone.crud_cards_have_name_header_and_four_lines", crudCards.cards && !crudCards.flip && crudCards.head.startsWith("Projects DB") && crudCards.lines.length === 4
    && /^Create\s*UC-02/i.test(crudCards.lines[0]) && /^Delete\s*n\/a/i.test(crudCards.lines[3]) && crudCards.lines[3].includes("projects are never deleted here"), JSON.stringify(crudCards));
  await ev(`document.querySelector(".top").style.visibility = "hidden"`);
  await screenshot("cards-phone-tab1-crud", ".tblset-crud-table");
  await ev(`document.querySelector(".top").style.visibility = ""`);
  const crudFlipBtn = await rectOf(".tblset-crud-table button[data-table-view=flip]");
  await tap(crudFlipBtn.x, crudFlipBtn.y);
  await ev("localStorage.removeItem('ga-table-view')");

  // ============================================================ (2) real touch on a phone: single viewer
  await goto("tab3");
  const expand = await rectOf(".expand");
  await tap(expand.x, expand.y);
  let st = await ev(VIEWER);
  record("touch.tap_expand_opens_viewer", st.open && st.p0 && st.p0.s > 0, `open=${st.open} scale=${st.p0 && st.p0.s.toFixed(3)}`);
  await screenshot("touch-viewer-open");
  const stage = await rectOf("#viewer-stage", false);
  const s0 = st.p0;
  await pinch(stage.x, stage.y, 80, 220);
  st = await ev(VIEWER);
  record("touch.two_finger_pinch_zooms", st.p0.s > s0.s * 1.5, `scale ${s0.s.toFixed(3)} -> ${st.p0.s.toFixed(3)}`);
  const before = st.p0;
  await drag(stage.x, stage.y, 60, 30);
  st = await ev(VIEWER);
  record("touch.one_finger_drag_pans", near(st.p0.x - before.x, 60, 6) && near(st.p0.y - before.y, 30, 6), `dx=${(st.p0.x - before.x).toFixed(1)} dy=${(st.p0.y - before.y).toFixed(1)}`);
  const fit = await rectOf("[data-viewer=reset]", false);
  await tap(fit.x, fit.y);
  const corner = await rectOf("#viewer-stage", false);
  await tap(corner.left + 6, corner.top + 6);
  st = await ev(VIEWER);
  record("touch.tap_backdrop_closes", !st.open, `open=${st.open}`);

  // ============================================================ (2b) real touch: compare mode, sync toggles, layout toggle
  await goto("tab5");
  const both = await rectOf(".ba-cols:not([hidden]) .expand-both");
  await tap(both.x, both.y);
  st = await ev(VIEWER);
  record("touch.compare_opens_two_panes_stacked_with_sync_off", st.open && !st.pane1.hidden && st.zoom === "false" && st.pan === "false" && st.layout === "stack",
    `open=${st.open} two=${!st.pane1.hidden} syncZoom=${st.zoom} syncPan=${st.pan} layout=${st.layout}`);
  const bar = await ev(`[...document.querySelectorAll("#viewer .viewer-bar button")].filter((b) => !b.hidden && b.offsetParent).map((b) => { const r = b.getBoundingClientRect(); return { n: b.dataset.viewer, l: r.left, r: r.right }; })`);
  record("phone.viewer_bar_controls_fit_the_screen", bar.length >= 7 && bar.every((b) => b.l >= -0.5 && b.r <= CW + 0.5), bar.map((b) => `${b.n}[${Math.round(b.l)}-${Math.round(b.r)}]`).join(" "));
  await screenshot("touch-compare-phone");
  const pane = async (i) => { const s = await ev(VIEWER); const p = i ? s.pane1 : s.pane0; return { x: p.x + p.w / 2, y: p.y + p.h / 2 }; };
  let a = (await ev(VIEWER)), c0 = await pane(0);
  await drag(c0.x, c0.y, 30, 15);
  let b = await ev(VIEWER);
  record("touch.compare_independent_when_sync_off", near(b.p0.x - a.p0.x, 30, 6) && near(b.p1.x, a.p1.x, 0.6) && near(b.p1.y, a.p1.y, 0.6), `pane0 dx=${(b.p0.x - a.p0.x).toFixed(1)}, pane1 dx=${(b.p1.x - a.p1.x).toFixed(2)}`);
  a = await ev(VIEWER);
  const panToggle = await rectOf("[data-viewer=sync-pan]", false);
  await tap(panToggle.x, panToggle.y);
  c0 = await pane(0);
  await drag(c0.x, c0.y, 30, 0);
  b = await ev(VIEWER);
  record("touch.compare_sync_pan_moves_both", a.pan === "false" && b.pan === "true" && near(b.p0.x - a.p0.x, 30, 6) && near(b.p1.x - a.p1.x, b.p0.x - a.p0.x, 1.5), `pan=${b.pan} d0=${(b.p0.x - a.p0.x).toFixed(1)} d1=${(b.p1.x - a.p1.x).toFixed(1)}`);
  const zoomToggle = await rectOf("[data-viewer=sync-zoom]", false);
  await tap(zoomToggle.x, zoomToggle.y);
  a = await ev(VIEWER);
  c0 = await pane(0);
  await pinch(c0.x, c0.y, 80, 200);
  b = await ev(VIEWER);
  record("touch.compare_sync_zoom_scales_both", b.zoom === "true" && b.p0.s > a.p0.s * 1.4 && near(b.p1.s, b.p0.s, 0.001), `zoom=${b.zoom} scales ${b.p0.s.toFixed(3)} / ${b.p1.s.toFixed(3)}`);
  for (const toggle of ["sync-zoom", "sync-pan"]) { const r = await rectOf(`[data-viewer=${toggle}]`, false); await tap(r.x, r.y); }
  a = await ev(VIEWER);
  c0 = await pane(0);
  await pinch(c0.x, c0.y, 80, 200);
  b = await ev(VIEWER);
  record("touch.compare_zoom_independent_after_sync_off", a.zoom === "false" && a.pan === "false" && b.p0.s > a.p0.s * 1.4 && near(b.p1.s, a.p1.s, 0.001), `pane0 ${a.p0.s.toFixed(3)} -> ${b.p0.s.toFixed(3)}, pane1 ${a.p1.s.toFixed(3)} -> ${b.p1.s.toFixed(3)}`);
  const lay = await rectOf("[data-viewer=layout-side]", false);
  const beforeLayout = (await ev(VIEWER)).p0;
  await tap(lay.x, lay.y);
  b = await ev(VIEWER);
  record("touch.layout_toggle_side_by_side_on_phone", b.layout === "side" && b.pane1.x > b.pane0.x + b.pane0.w - 2 && Math.abs(b.pane0.y - b.pane1.y) < 2 && (b.p0.s !== beforeLayout.s || b.p0.x !== beforeLayout.x),
    `layout=${b.layout} pane0.x=${Math.round(b.pane0.x)} pane1.x=${Math.round(b.pane1.x)} refit=${b.p0.s !== beforeLayout.s || b.p0.x !== beforeLayout.x}`);
  await screenshot("touch-compare-phone-side-by-side");
  const stackBtn = await rectOf("[data-viewer=layout-stack]", false);
  await tap(stackBtn.x, stackBtn.y);
  b = await ev(VIEWER);
  record("touch.layout_toggle_back_to_top_bottom", b.layout === "stack" && b.pane1.y >= b.pane0.y + b.pane0.h - 2, `layout=${b.layout}`);
  const x = await rectOf("[data-viewer=close]", false);
  await tap(x.x, x.y);
  st = await ev(VIEWER);
  record("touch.close_button_closes_compare", !st.open, `open=${st.open}`);

  // ============================================================ layout toggle on desktop (auto -> user choice -> remembered)
  await emulate("desktop");
  await goto("tab5");
  await ev("localStorage.removeItem('ga-viewer-layout')");
  await goto("tab5");  // the page reads the saved choice at load
  await ev(`act().querySelector(".ba-cols:not([hidden]) .expand-both").click()`);
  st = await ev(VIEWER);
  record("desktop.layout_auto_is_side_by_side", st.layout === "side" && st.pane1.x > st.pane0.x + st.pane0.w - 2, `layout=${st.layout}`);
  await screenshot("desktop-compare-side-by-side");
  const t0 = st.p0;
  await ev(`document.querySelector("[data-viewer=layout-stack]").click()`);
  st = await ev(VIEWER);
  record("desktop.layout_toggle_stack_refits_and_is_remembered", st.layout === "stack" && st.pane1.y >= st.pane0.y + st.pane0.h - 2 && (st.p0.s !== t0.s || st.p0.x !== t0.x)
    && (await ev("localStorage.getItem('ga-viewer-layout')")) === "stack", `layout=${st.layout} saved=${await ev("localStorage.getItem('ga-viewer-layout')")}`);
  await screenshot("desktop-compare-top-bottom");
  await ev(`document.querySelector("[data-viewer=close]").click()`);
  await goto("tab5");
  await ev(`act().querySelector(".ba-cols:not([hidden]) .expand-both").click()`);
  st = await ev(VIEWER);
  record("desktop.layout_choice_survives_reload", st.layout === "stack", `layout after reload=${st.layout}`);
  await ev(`document.querySelector("[data-viewer=close]").click(); localStorage.removeItem('ga-viewer-layout')`);

  await goto("tab1");
  const wide = await ev(`(() => { const cells = [...act().querySelectorAll(".tbl-normal td")];
    return { cells: cells.length, tableCell: cells.every((c) => getComputedStyle(c).display === "table-cell"), cardsHidden: getComputedStyle(act().querySelector(".item-cards")).display === "none",
      columns: [...act().querySelectorAll(".tbl-normal .uc-table th")].map((h) => h.innerText.trim()) }; })()`);
  const hiddenOnDesktop = await ev(`(() => ({ flip: getComputedStyle(act().querySelector(".tbl-flip")).display, toggle: getComputedStyle(act().querySelector(".view-toggle")).display }))()`);
  record("desktop.flip_and_toggle_hidden_on_wide_screens", hiddenOnDesktop.flip === "none" && hiddenOnDesktop.toggle === "none", JSON.stringify(hiddenOnDesktop));
  record("desktop.tables_stay_tables_on_wide_screens", wide.cells > 0 && wide.tableCell && wide.cardsHidden && JSON.stringify(wide.columns) === JSON.stringify(["Use case", "Tier", "Description", "Traced from"]), JSON.stringify(wide));


  // ---- top bar hides while scrolling down and returns on scrolling up (desktop)
  await goto("tab4");
  await ev("document.documentElement.style.scrollBehavior = 'auto'");
  const dTop0 = await headerTop();
  const dShownSide = await ev(`act().querySelector(".side").getBoundingClientRect().top`);
  await scrollPage(900);
  const dHidden = await headerTop();
  const dSideHidden = await ev(`act().querySelector(".side").getBoundingClientRect().top`);
  const dVar = await ev("getComputedStyle(document.documentElement).getPropertyValue('--header-h').trim()");
  await scrollPage(780);
  const dShown = await headerTop();
  const dBarHeight = await ev(`document.querySelector(".top").offsetHeight`);
  const dSideShown = await ev(`act().querySelector(".side").getBoundingClientRect().top`);
  record("desktop.header_shown_at_top", near(dTop0, 0, 0.5), `top=${dTop0}`);
  record("desktop.header_hides_on_scroll_down", dHidden < -20 && dVar === "0px", `top after scrolling down=${dHidden}, --header-h=${dVar}`);
  record("desktop.header_shows_on_scroll_up", near(dShown, 0, 0.5), `top after scrolling up=${dShown}`);
  record("desktop.side_index_offset_follows_the_bar", near(dSideHidden, 12, 2) && dSideShown >= dBarHeight + 10, `side top: bar hidden ${dSideHidden}, bar shown ${dSideShown} (bar height ${dBarHeight}), at top ${dShownSide}`);
  await scrollPage(900);
  await ev(`document.querySelector(".nav a").focus()`);
  await sleep(450);
  const dFocus = await headerTop();
  record("desktop.header_shows_with_keyboard_focus", near(dFocus, 0, 0.5), `top with focus inside the bar=${dFocus}`);
  await ev("document.activeElement.blur()");
  await scrollPage(0);
  await scrollPage(900);
  await scrollPage(30);
  record("desktop.header_shown_near_the_top", near(await headerTop(), 0, 0.5), `top at scrollY 30=${await headerTop()}`);
  await scrollPage(0);
  await ev(`act().querySelector('.side a[href="#UC-03"]').click()`);
  await sleep(700);
  record("desktop.header_stays_shown_when_the_side_index_is_used", near(await headerTop(), 0, 0.5), `top after jumping via the side index=${await headerTop()} scrollY=${await ev("scrollY")}`);


  // ---- UC sequence diagrams: arrows this UC adds / changes are coloured and tagged (desktop)
  await goto("tab4");
  const seq = await ev(stepProbe("UC-02"));
  record("desktop.seq_added_changed_unchanged_use_two_colours_and_neutral", seq.addedStroke === "rgb(31, 111, 168)" && seq.changedStroke === "rgb(184, 120, 0)" && seq.neutralStroke === "rgb(94, 93, 89)"
    && seq.nAdded >= 2 && seq.nChanged >= 2, JSON.stringify(seq));
  record("desktop.seq_markers_not_colour_only_and_legend_above", seq.addedGlyphs && seq.changedGlyphs && /Added in this use case/.test(seq.legendText) && /Changed in this use case/.test(seq.legendText) && /Unchanged/.test(seq.legendText)
    && seq.legendBottom <= seq.svgTop + 1, JSON.stringify({ g: [seq.addedGlyphs, seq.changedGlyphs], legend: seq.legendText, legendBottom: seq.legendBottom, svgTop: seq.svgTop }));
  await ev(`act().querySelector('#UC-02 .tog[data-fragment="bad-queue"]').click()`);
  await sleep(300);
  const frag = await ev(`(() => { const g = act().querySelector('#UC-02 svg[data-reflow] [data-fragment="bad-queue"]'); const marked = [...g.querySelectorAll('g[data-change]')];
    return { shown: g.getAttribute("display") !== "none" && g.getBoundingClientRect().height > 0, marked: marked.length, stroke: marked[0] && getComputedStyle(marked[0].querySelector("line, path")).stroke }; })()`);
  record("desktop.seq_alt_fragment_arrows_are_marked_when_toggled_on", frag.shown && frag.marked >= 2 && frag.stroke === "rgb(31, 111, 168)", JSON.stringify(frag));
  await screenshot("seq-changes-desktop-tab4", "#UC-02 .card");
  await ev(`act().querySelector("#UC-02 .diagram .expand").click()`);
  await sleep(500);
  const viewerSeq = await ev(`(() => { const v = document.getElementById("viewer"); const legend = document.getElementById("viewer-legend"); const clone = v.querySelector("svg");
    const changed = clone.querySelector('g[data-change="changed"] line, g[data-change="changed"] path');
    return { open: !v.hidden, legendShown: !legend.hidden && /Added in this use case/.test(legend.innerText), cloneChanged: clone.querySelectorAll("g[data-change]").length, stroke: changed && getComputedStyle(changed).stroke, marker: changed && changed.getAttribute("marker-end") }; })()`);
  record("desktop.seq_viewer_keeps_colours_markers_and_legend", viewerSeq.open && viewerSeq.legendShown && viewerSeq.cloneChanged >= 4 && viewerSeq.stroke === "rgb(184, 120, 0)" && /^url\(#v0-uc-02-arrow-changed\)$/.test(viewerSeq.marker || ""), JSON.stringify(viewerSeq));
  await screenshot("seq-changes-desktop-viewer");
  await ev(`document.querySelector('[data-viewer="close"]').click()`);
  await sleep(200);

  // ============================================================ (3) Thai
  const GLYPHS = `(() => {
    const draw = (s) => { const c = document.createElement("canvas"); c.width = 240; c.height = 40; const x = c.getContext("2d"); x.font = "24px " + getComputedStyle(document.body).fontFamily; x.fillText(s, 4, 28); return { px: x.getImageData(0, 0, 240, 40).data, w: x.measureText(s).width }; };
    const thai = draw("\\u0e01\\u0e02\\u0e04\\u0e07\\u0e08\\u0e09"), tofu = draw("\\uFFFF\\uFFFF\\uFFFF\\uFFFF\\uFFFF\\uFFFF");
    let ink = 0, diff = 0;
    for (let i = 0; i < thai.px.length; i += 4) { if (thai.px[i + 3] > 0) ink++; if (thai.px[i] !== tofu.px[i] || thai.px[i + 3] !== tofu.px[i + 3]) diff++; }
    const loaded = [...document.fonts].filter((f) => f.status === "loaded").map((f) => f.family.replace(/^["']|["']$/g, ""));
    const hasMitr = loaded.includes("Mitr"), hasAnuphan = loaded.includes("Anuphan");
    const web = ["Mitr", "Anuphan"].map((f) => f + ":" + loaded.includes(f)).join(",");
    return { ink, diff, thaiWidth: thai.w, tofuWidth: tofu.w, webFonts: web, hasMitr, hasAnuphan, lang: document.documentElement.lang };
  })()`;
  const TABS_FIT = `[...document.querySelectorAll(".tab")].filter((t) => t.scrollWidth > t.clientWidth + 1).map((t) => t.textContent.trim())`;
  for (const kind of ["desktop", "phone"]) {
    await emulate(kind);
    await goto("tab5", { lang: "th" });
    await ev(`act().querySelectorAll("details").forEach((d) => { d.open = true; })`);
    await sleep(200);
    const g = await ev(GLYPHS);
    record(`thai.glyphs_render_${kind}`, g.lang === "th" && g.hasMitr && g.hasAnuphan && g.ink > 50 && g.diff > 200 && Math.abs(g.thaiWidth - g.tofuWidth) > 0.5, `ink=${g.ink} differs-from-tofu=${g.diff} width ${g.thaiWidth.toFixed(1)} vs tofu ${g.tofuWidth.toFixed(1)}; web fonts loaded: ${g.webFonts}`);
    await screenshot(`thai-${kind}-tab5-data-dictionary`, "#CMP-DB .dictionary");
    await screenshot(`thai-${kind}-tab5-files-list`, "#CMP-DB .files");
    for (const page of PAGES) {
      await goto(page, { lang: "th" });
      await ev(`act().querySelectorAll("details").forEach((d) => { d.open = true; })`);
      const o = await ev(overflowJs());
      const clipped = await ev(TABS_FIT);
      record(`thai.no_overflow_${kind}.${page}`, (kind === "phone" ? o.sw === o.vw : o.sw <= o.vw) && o.bad.length === 0 && clipped.length === 0, `scrollWidth ${o.sw} vs ${o.vw}; offenders: ${o.bad.join(" | ") || "none"}; clipped tabs: ${clipped.join(",") || "none"}`);
    }
    await goto("tab4", { lang: "th" });
    await screenshot(`thai-${kind}-tab4-touchpoints`, ".uc .grid3");
    await goto("tab5", { lang: "th" });
    await screenshot(`thai-${kind}-tab5-full`);
  }

  // ============================================================ (4) Standalone pages (optional --standalone <dir>)
  if (standalone) {
    const viewports = [
      { label: "360", kind: "phone", size: { width: 360, height: 800 } },
      { label: "390", kind: "phone", size: PHONE },
      { label: "desktop", kind: "desktop", size: DESKTOP },
    ];
    const signoffFile = path.join(standalone, "signoff.html");
    if (fs.existsSync(signoffFile)) {
      for (const vp of viewports) {
        await emulate(vp.kind, vp.size);
        for (const tab of ["overview", "usecases"]) {
          await gotoFile(signoffFile, { hash: `#${tab}` });
          const o = await ev(overflowJs());
          record(`standalone.signoff.overflow_${vp.label}.${tab}`, (vp.kind === "phone" ? o.sw === o.vw : o.sw <= o.vw) && o.bad.length === 0,
            `scrollWidth ${o.sw} vs ${o.vw}; offenders: ${o.bad.join(" | ") || "none"}`);
        }
      }
      // 390px phone: hamburger toggle (0px content shift), details toggle, EN <-> TH toggle
      await emulate("phone", PHONE);
      await gotoFile(signoffFile, { hash: "#usecases" });
      await screenshot("standalone-signoff-phone390");
      const soMob = await ev(`(() => {
        const btn = document.querySelector(".so-idx-toggle");
        const side = document.querySelector(".so-side-wrap > .side");
        const main = document.querySelector(".so-split .main-col");
        const r0 = main.getBoundingClientRect();
        const vis = getComputedStyle(btn).display !== "none";
        const initClosed = getComputedStyle(side).display === "none";
        btn.click();
        const r1 = main.getBoundingClientRect();
        const opened = side.getBoundingClientRect().height > 20;
        const shift = Math.abs(r1.left - r0.left) + Math.abs(r1.top - r0.top) + Math.abs(r1.width - r0.width);
        side.querySelector("a").click();
        const closed = getComputedStyle(side).display === "none";
        return { vis, initClosed, opened, shift, closed };
      })()`);
      record("standalone.signoff.phone_hamburger", soMob.vis && soMob.initClosed && soMob.opened && soMob.shift < 1 && soMob.closed, JSON.stringify(soMob));

      const soDet = await ev(`(() => {
        const diag = document.querySelector("details.so-diag");
        const raw = document.querySelector("details.so-raw");
        const diagOpen = !!(diag && diag.open);
        const rawInitClosed = !!(raw && !raw.open);
        if (raw) raw.querySelector("summary").click();
        const rawOpened = !!(raw && raw.open);
        return { diagOpen, rawInitClosed, rawOpened };
      })()`);
      record("standalone.signoff.details_toggle", soDet.diagOpen && soDet.rawInitClosed && soDet.rawOpened, JSON.stringify(soDet));

      await ev(`document.querySelector('[data-set-lang="th"]').click()`);
      await sleep(150);
      const soTh = await ev(`(() => ({ lang: document.documentElement.lang, text: document.body.innerText }))()`);
      const soThOv = await ev(overflowJs());
      await ev(`document.querySelector('[data-set-lang="en"]').click()`);
      await sleep(100);
      const soEnLang = await ev(`document.documentElement.lang`);
      record("standalone.signoff.lang_toggle", soTh.lang === "th" && soEnLang === "en" && /สรุป PDF/.test(soTh.text) && /ขั้นตอน/.test(soTh.text) && soThOv.sw === soThOv.vw && soThOv.bad.length === 0,
        `th=${soTh.lang} en=${soEnLang} sw=${soThOv.sw}/${soThOv.vw}`);

      // Desktop: index pin/unpin toggle + screenshot
      await emulate("desktop");
      await gotoFile(signoffFile, { hash: "#usecases" });
      await screenshot("standalone-signoff-desktop");
      const soDesk = await ev(`(() => {
        const btn = document.querySelector(".so-idx-toggle");
        const init = btn.getAttribute("aria-expanded");
        btn.click();
        const pinned = btn.getAttribute("aria-expanded");
        btn.click();
        const unpinned = btn.getAttribute("aria-expanded");
        return { init, pinned, unpinned };
      })()`);
      record("standalone.signoff.desktop_index_toggle", soDesk.init === "false" && soDesk.pinned === "true" && soDesk.unpinned === "false", JSON.stringify(soDesk));
    } else {
      record("standalone.signoff.present", false, `missing ${signoffFile}`);
    }

    const skillEvalFile = path.join(standalone, "skill-eval.html");
    if (fs.existsSync(skillEvalFile)) {
      for (const vp of viewports) {
        await emulate(vp.kind, vp.size);
        await gotoFile(skillEvalFile);
        const o = await ev(overflowJs());
        record(`standalone.skill_eval.overflow_${vp.label}`, (vp.kind === "phone" ? o.sw === o.vw : o.sw <= o.vw) && o.bad.length === 0,
          `scrollWidth ${o.sw} vs ${o.vw}; offenders: ${o.bad.join(" | ") || "none"}`);
      }
      // 390px phone: table_set flip/cards toggle, hamburger toggle (0px shift), details toggle, EN <-> TH toggle
      await emulate("phone", PHONE);
      await gotoFile(skillEvalFile);
      await screenshot("standalone-skill-eval-phone390");
      const seTblOpen = await ev(`(() => {
        const flipBtn = document.querySelector('.view-toggle [data-table-view="flip"]');
        const cardsBtn = document.querySelector('.view-toggle [data-table-view="cards"]');
        if (!flipBtn || !cardsBtn) return { ok: false, reason: "missing toggle buttons" };
        const initFlip = flipBtn.getAttribute("aria-pressed") === "true" && getComputedStyle(document.querySelector(".tbl-flip")).display !== "none";
        cardsBtn.click();
        const cardsShown = cardsBtn.getAttribute("aria-pressed") === "true" && getComputedStyle(document.querySelector(".item-cards")).display !== "none";
        return { ok: initFlip && cardsShown, initFlip, cardsShown };
      })()`);
      const seCardsOv = await ev(overflowJs());
      const seBackFlip = await ev(`(() => {
        const flipBtn = document.querySelector('.view-toggle [data-table-view="flip"]');
        if (!flipBtn) return false;
        flipBtn.click();
        return flipBtn.getAttribute("aria-pressed") === "true";
      })()`);
      record("standalone.skill_eval.table_toggle", seTblOpen.ok && seBackFlip && seCardsOv.sw === seCardsOv.vw && seCardsOv.bad.length === 0, JSON.stringify({ ...seTblOpen, backFlip: seBackFlip, sw: seCardsOv.sw, vw: seCardsOv.vw, bad: seCardsOv.bad }));

      const seMob = await ev(`(() => {
        const btn = document.querySelector(".se-idx-toggle");
        const side = document.querySelector(".se-side-wrap > .side");
        const main = document.querySelector(".se-split .main-col");
        const r0 = main.getBoundingClientRect();
        const vis = getComputedStyle(btn).display !== "none";
        const initClosed = getComputedStyle(side).display === "none";
        btn.click();
        const r1 = main.getBoundingClientRect();
        const opened = side.getBoundingClientRect().height > 20;
        const shift = Math.abs(r1.left - r0.left) + Math.abs(r1.top - r0.top) + Math.abs(r1.width - r0.width);
        side.querySelector("a").click();
        const closed = getComputedStyle(side).display === "none";
        return { vis, initClosed, opened, shift, closed };
      })()`);
      record("standalone.skill_eval.phone_hamburger", seMob.vis && seMob.initClosed && seMob.opened && seMob.shift < 1 && seMob.closed, JSON.stringify(seMob));

      const seDet = await ev(`(() => {
        const passRun = document.querySelector("details.se-run:not([open])");
        const tool = document.querySelector("details.se-tool:not([open])");
        const hadClosed = !!(passRun && tool);
        if (passRun) passRun.querySelector("summary").click();
        if (tool) tool.querySelector("summary").click();
        return { hadClosed, runOpened: !!(passRun && passRun.open), toolOpened: !!(tool && tool.open) };
      })()`);
      record("standalone.skill_eval.details_toggle", seDet.hadClosed && seDet.runOpened && seDet.toolOpened, JSON.stringify(seDet));

      await ev(`document.querySelector('[data-set-lang="th"]').click()`);
      await sleep(150);
      const seTh = await ev(`(() => ({ lang: document.documentElement.lang, text: document.body.innerText }))()`);
      const seThOv = await ev(overflowJs());
      await ev(`document.querySelector('[data-set-lang="en"]').click()`);
      await sleep(100);
      const seEnLang = await ev(`document.documentElement.lang`);
      record("standalone.skill_eval.lang_toggle", seTh.lang === "th" && seEnLang === "en" && /ผลทดสอบสกิล/.test(seTh.text) && /บทสนทนา/.test(seTh.text) && /ผลตรวจ/.test(seTh.text) && seThOv.sw === seThOv.vw && seThOv.bad.length === 0,
        `th=${seTh.lang} en=${seEnLang} sw=${seThOv.sw}/${seThOv.vw}`);

      // Desktop: tables stay normal tables + screenshot
      await emulate("desktop");
      await gotoFile(skillEvalFile);
      await screenshot("standalone-skill-eval-desktop");
      const seDesk = await ev(`(() => ({
        flip: getComputedStyle(document.querySelector(".tbl-flip")).display,
        toggle: getComputedStyle(document.querySelector(".view-toggle")).display,
        cards: getComputedStyle(document.querySelector(".item-cards")).display,
        cells: document.querySelectorAll(".tbl-normal td").length,
      }))()`);
      record("standalone.skill_eval.desktop_tables", seDesk.flip === "none" && seDesk.toggle === "none" && seDesk.cards === "none" && seDesk.cells > 0, JSON.stringify(seDesk));
    } else {
      record("standalone.skill_eval.present", false, `missing ${skillEvalFile}`);
    }
  }
}

try {
  await main();
} catch (error) {
  record("harness.error", false, error.stack || error.message);
}
results._shots = shotPaths;
console.log("RESULT:" + JSON.stringify(results));
cleanup(0);
