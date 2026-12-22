// BAW monitor: page logic, core (no external libraries). The server does the work: PNGs and JSON.
// app.js: state, days, V_Phi, banner, tabs, job runner, Overview, period + Summary.
// dq.js: PSD, Fit results, Coverage, RMS, Spectrogram.  an.js: OF config, Rayleigh, Filtered (OF), Event inspector.
"use strict";

const GROUPS = ["rk08", "rk27", "tb", "other"];
const AUTO_REFRESH_MS = 5 * 60 * 1000;      // new days / entries cached by the daemon
const POLL_MS = 1000;                       // progress of a running computation

const S = {
  days: [], defaultDays: [], shown: [], custom: false,
  ov: null, crystal: "rk08", units: "V", zoom: 4, centre: true,
  vphiDefault: {}, vphiOverride: {},
  macro: "dq", sub: { dq: "overview", an: "summary" },
  period: null, periodInfo: null, cfg: "", sum: null, sumJob: null, refresh: 0,
};
const TABS = {};            // name -> {macro, enter(), daysChanged(), periodChanged(), crystalChanged(), unitsChanged()}

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const groupOf = (tone) => GROUPS.find((g) => tone.startsWith(g + "_")) || "other";

async function api(url, method = "GET", body = undefined) {
  const r = await fetch(url, { method, body });
  let j;
  try { j = await r.json(); } catch { throw new Error(`${r.status} ${r.statusText}`); }
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

// ------------------------------------------------------------ time (Rome)
const ROME_FMT = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Rome", year: "numeric", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit",
  second: "2-digit", hourCycle: "h23",
});
const ROME_ISO = new Intl.DateTimeFormat("sv-SE", {      // sv-SE: "YYYY-MM-DD HH:MM:SS"
  timeZone: "Europe/Rome", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  second: "2-digit", hourCycle: "h23",
});
function romeStamp(t) {     // "20 Dec 13:05:02"
  const p = Object.fromEntries(ROME_FMT.formatToParts(new Date(t * 1000)).map((x) => [x.type, x.value]));
  return `${p.day} ${p.month} ${p.hour}:${p.minute}:${p.second}`;
}
function romeIso(t) {       // "2026-12-20 13:05:02.123" (the Event inspector's format)
  const ms = Math.round((t - Math.floor(t)) * 1000);
  const s = ROME_ISO.format(new Date(Math.floor(t) * 1000));
  return `${s}.${String(Math.min(ms, 999)).padStart(3, "0")}`;
}
const TIME_RE = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/;

function shortFiles(names) {
  if (!names.length) return "none";
  if (names.length <= 3) return names.join(", ");
  return `${names.length} (${names[0]} … ${names[names.length - 1]})`;
}

const TAB10 = { "tab:blue": "#1f77b4", "tab:orange": "#ff7f0e", "tab:green": "#2ca02c", "tab:purple": "#9467bd",
  "tab:brown": "#8c564b", "tab:pink": "#e377c2", "tab:olive": "#bcbd22" };
const cssColor = (c) => TAB10[c] || c;

// ------------------------------------------------------------ URL state (shareable links)
function readHash() {
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get("tab") === "an") S.macro = "an";
  const sub = h.get("sub");
  if (sub && TABS[sub] && document.querySelector(`nav.sub button[data-sub="${sub}"]`)) S.sub[TABS[sub].macro] = sub;
  if (GROUPS.includes(h.get("crystal"))) S.crystal = h.get("crystal");
  if (h.get("units") === "flux") S.units = "flux";
  if (h.get("days")) { S.shown = h.get("days").split(","); S.custom = true; }
  if (h.get("from") && h.get("to")) S.period = { from: h.get("from"), to: h.get("to") };
  if (h.get("cfg")) S.cfg = h.get("cfg");
  if (h.get("ev")) EV.wanted = h.get("ev");
}
function writeHash() {
  const h = new URLSearchParams();
  h.set("tab", S.macro);
  h.set("sub", S.sub[S.macro]);
  h.set("crystal", S.crystal);
  if (S.units === "flux") h.set("units", "flux");
  if (S.custom) h.set("days", S.shown.join(","));
  if (S.period) { h.set("from", S.period.from); h.set("to", S.period.to); }
  if (S.cfg) h.set("cfg", S.cfg);
  if (EV.time) h.set("ev", EV.time);
  history.replaceState(null, "", "#" + h.toString());
}

// ------------------------------------------------------------ job runner (progress bar + Stop)
// One per tab. run() asks the server (POST starts the job of these inputs, GET only looks), polls the
// progress and resolves with the final status when done, or null (error, stopped, superseded).
class JobRunner {
  constructor(kind, host) {
    this.kind = kind;
    this.gen = 0;
    this.id = null;
    host.classList.add("jobui");
    host.innerHTML = `<button class="stop" disabled>Stop</button><span class="progress"><span></span></span>
      <span class="muted msg"></span>`;
    this.btn = host.querySelector("button");
    this.bar = host.querySelector(".progress span");
    this.msgEl = host.querySelector(".msg");
    this.btn.onclick = () => this.stop();
  }

  async run(params, start) {
    const gen = ++this.gen;
    const url = `/api/job/${this.kind}?${new URLSearchParams(params)}`;
    let st;
    try { st = await api(url, start ? "POST" : "GET"); } catch (e) { this.fail(e); return null; }
    while (gen === this.gen) {
      this.show(st);
      if (st.state === "done") return st;
      if (st.state !== "queued" && st.state !== "running") return null;
      await sleep(POLL_MS);
      if (gen !== this.gen) return null;
      try { st = await api(url); } catch (e) { this.fail(e); return null; }
    }
    return null;
  }

  forget() { this.gen++; this.show({ state: "none" }); }

  fail(e) { this.btn.disabled = true; this.bar.style.width = "0"; this.msgEl.textContent = `error: ${e.message}`; }

  async stop() {
    if (!this.id) return;
    try { this.show(await api(`/api/job/stop?id=${this.id}`, "POST")); } catch (e) { this.fail(e); }
  }

  show(st) {
    this.id = st.id || null;
    const running = st.state === "queued" || st.state === "running";
    this.btn.disabled = !running;
    const frac = st.total ? st.done / st.total : st.state === "done" ? 1 : 0;
    this.bar.style.width = `${Math.round(100 * Math.min(frac, 1))}%`;
    const msg = {
      none: "not computed: press the button", queued: "queued (other computations first)",
      running: `${st.done}${st.total ? "/" + st.total : ""}  ${st.msg || ""}`,
      done: `done in ${(st.elapsed || 0).toFixed(1)} s`, cancelled: "stopped", error: `error: ${st.error}`,
    }[st.state];
    this.msgEl.textContent = msg || st.state;
  }
}

// ------------------------------------------------------------ days (left panel)
async function loadDays() {
  const j = await api("/api/days");
  S.days = j.days;
  const u = j.usage;               // missing: a server older than this page (restart it)
  $("cache-note").textContent = u ? `cache: ${(u.bytes / 1e9).toFixed(2)} GB of ${(u.max_bytes / 1e9).toFixed(0)} GB ` +
    `(~0.15 GB and ~4 min per day; above the limit the days written longest ago are removed)`
    : "the web server runs older code than this page: restart it (web_server.sh restart)";
  const changed = j.default.join() !== S.defaultDays.join();
  S.defaultDays = j.default;
  renderDays();
  return changed;
}

function renderDays() {
  const shown = new Set(S.shown);
  $("days").innerHTML = S.days.map((d) =>
    `<li class="${shown.has(d.name) ? "shown" : ""}"><label>
       <input type="checkbox" value="${esc(d.name)}" ${shown.has(d.name) ? "checked" : ""}>
       <span title="${esc(d.name)}">${esc(d.date)}</span><span class="n" title="tones cached">${d.cached_tones || "–"}</span>
     </label></li>`).join("");
}

async function showDays(names, custom) {
  S.shown = names;
  S.custom = custom;
  writeHash();
  renderDays();
  await loadOverview();
  for (const t of Object.values(TABS)) if (t.daysChanged) t.daysChanged();
  const cur = TABS[S.sub.dq];
  if (S.macro === "dq" && cur.enter && S.sub.dq !== "overview") cur.enter();
}
const filesParam = () => S.shown.join(",");

// ------------------------------------------------------------ V_Phi (left panel)
function renderVphi() {
  const rows = (S.ov && S.ov.vphi) || {};
  $("vphi").innerHTML = ["rk08", "rk27", "tb"].map((c) => {
    const r = rows[c];
    const val = S.vphiOverride[c] ?? (r ? r.V_phi : "");
    const mod = c in S.vphiOverride;
    return `<tr><td><b>${c}</b></td><td>${r ? `${esc(r.squid)} (ch ${esc(r.channel)})` : ""}</td>
      <td><input data-crystal="${c}" value="${val}"></td>
      <td><span class="flag ${mod ? "mod" : "def"}">${mod ? "MODIFIED" : "default"}</span></td></tr>`;
  }).join("");
  const dates = Object.values(rows).filter(Boolean).map((r) => r.valid_from).sort();
  $("vphi-note").textContent = dates.length ? `table: runs/Run12/monitoring/squid_calibration.csv, valid from ${dates[dates.length - 1]}`
    : "no calibration row before these days";
}

function vphiEdited(input) {
  const c = input.dataset.crystal;
  const v = parseFloat(input.value);
  const d = S.ov && S.ov.vphi[c] ? S.ov.vphi[c].V_phi : null;
  if (!(v > 0) || (d !== null && Math.abs(v - d) < 1e-12)) delete S.vphiOverride[c];
  else S.vphiOverride[c] = v;
  vphiChanged();
}
function vphiChanged() {
  renderVphi();
  for (const t of Object.values(TABS)) if (t.unitsChanged) t.unitsChanged();
}
function vphiParams(q) {          // vphi_<crystal> of the overrides, for the PSD pictures and fit table
  for (const [c, v] of Object.entries(S.vphiOverride)) q.set(`vphi_${c}`, v);
  return q;
}

// ------------------------------------------------------------ banner (+ cryostat temperatures, Grafana)
function renderBanner() {
  const b = $("banner");
  if (S.macro === "an") {
    const info = S.periodInfo;
    if (!info) { b.innerHTML = `<div class="title">Analysis period</div><div class="big">…</div>`; return; }
    const unread = info.unread.length ? `, not read (open): ${info.unread.join(", ")}` : "";
    b.innerHTML = `<div class="title">Analysis period (continuous data, any files)</div>
      <div class="big">${esc(info.from)} → ${esc(info.to)}</div>
      <div>${info.hours.toFixed(1)} h, covered by .gw data ${info.covered_h.toFixed(1)} h; files: ${esc(shortFiles(info.files))}${esc(unread)}</div>
      <div class="muted">OF parameters: ${esc(cfgLabel())}</div>`;
    setCryo(`/plot/cryo?${new URLSearchParams({ from: info.from, to: info.to })}`);
    return;
  }
  const days = (S.ov && S.ov.days) || [];
  let h = `<div class="title">Days shown ${S.custom ? "(custom selection)" : "(last 2 closed days)"}</div>`;
  if (!days.length) h += `<div class="big">no day loaded yet</div>`;
  for (const d of days) {
    const t = d.timing;
    const tim = t === null ? "timing not checked" : `${t.ok ? "timing OK" : "TIMING PROBLEM"}, ${t.hours.toFixed(1)} h of data`;
    const col = cssColor(d.color);
    h += `<div class="day"><span class="swatch" style="background:${col}"></span>
      <span class="date" style="color:${col}">${esc(d.date)}</span>
      <span class="${t && !t.ok ? "bad" : ""}">${esc(d.name)} &nbsp; ${tim}</span></div>`;
  }
  b.innerHTML = h;
  setCryo(S.shown.length ? `/plot/cryo?${new URLSearchParams({ files: filesParam(), r: S.refresh })}` : null);
}

function setCryo(url) {
  const img = $("cryo");
  if (!url) { img.classList.add("hidden"); return; }
  img.classList.remove("hidden");
  if (img.getAttribute("src") !== url) img.src = url;
}

// ------------------------------------------------------------ crystal / units bars (shared)
function crystalCounts() {        // tones per crystal of the days shown (from the Overview)
  const t = (S.ov && S.ov.tones) || {};
  return Object.fromEntries(GROUPS.map((g) => [g, (t[g] || []).length]));
}

function renderCrystalBars() {
  const n = crystalCounts();
  document.querySelectorAll(".crystals").forEach((el, k) => {
    const withAll = el.dataset.all === "1";
    const cur = withAll ? OF.crystal : S.crystal;
    const opts = GROUPS.filter((g) => g !== "other" || n.other).concat(withAll ? ["all"] : []);
    el.innerHTML = opts.map((g) =>
      `<label><input type="radio" name="crystal-${k}" value="${g}" ${g === cur ? "checked" : ""}> ${g}${
        g in n && S.macro === "dq" ? ` <span class="muted">(${n[g]})</span>` : ""}</label>`).join("");
  });
}

function setCrystal(g) {
  S.crystal = g;
  writeHash();
  renderCrystalBars();
  const t = TABS[S.sub[S.macro]];
  if (t && t.crystalChanged) t.crystalChanged();
}

// ------------------------------------------------------------ tabs
function showTab() {
  const macro = S.macro, sub = S.sub[macro];
  document.querySelectorAll("nav.macro button").forEach((b) => b.classList.toggle("active", b.dataset.macro === macro));
  $("macro-dq").classList.toggle("hidden", macro !== "dq");
  $("macro-an").classList.toggle("hidden", macro !== "an");
  document.querySelectorAll(`nav.sub[data-macro=${macro}] button`).forEach((b) => b.classList.toggle("active", b.dataset.sub === sub));
  document.querySelectorAll(`#macro-${macro} .tab`).forEach((el) => el.classList.toggle("hidden", el.dataset.tab !== sub));
  // shared bars: crystal/units on the DQ tabs that use them, Summary thresholds on Summary and Rayleigh
  const dqBar = document.querySelector("#macro-dq > .crystal-bar");
  dqBar.classList.toggle("hidden", sub === "coverage");
  dqBar.querySelector(".units-bar").classList.toggle("hidden", !["overview", "psd", "fits"].includes(sub));
  document.querySelector(".sum-bar").classList.toggle("hidden", !["summary", "ray"].includes(sub));
  // greyed out, still usable: the days in Analysis; the period in the Event inspector (one instant)
  $("days-box").classList.toggle("dim", macro === "an");
  const ev = macro === "an" && sub === "event";
  document.querySelector(".banner").classList.toggle("dim", ev);
  $("per-bar").classList.toggle("dim", ev);
}

async function setTab(macro, sub) {
  S.macro = macro;
  if (sub) S.sub[macro] = sub;
  writeHash();
  showTab();
  renderCrystalBars();
  if (macro === "an" && !S.periodInfo) { await enterAnalysis(); return; }    // it enters the tab
  renderBanner();
  const t = TABS[S.sub[macro]];
  if (t && t.enter) t.enter();
}

// ------------------------------------------------------------ Overview
async function loadOverview() {
  if (!S.shown.length) { S.ov = null; renderBanner(); renderGrid(); return; }
  $("ov-info").textContent = "loading…";
  try {
    S.ov = await api(`/api/overview?files=${encodeURIComponent(filesParam())}`);
  } catch (e) {
    $("ov-info").textContent = `error: ${e.message}`;
    return;
  }
  renderCrystalBars();
  renderVphi();
  if (S.macro === "dq") renderBanner();
  renderGrid();
}

function plotUrl(tone) {
  const crystal = groupOf(tone);
  const q = new URLSearchParams({ files: filesParam(), tone, zoom: S.zoom, units: S.units,
    centre: S.centre ? "1" : "0", r: S.refresh });
  if (crystal in S.vphiOverride) q.set("vphi", S.vphiOverride[crystal]);
  return `/plot/overview?${q}`;
}

function renderGrid() {
  const grid = $("ov-grid");
  if (!S.ov) { grid.innerHTML = `<p class="muted">no cached days yet: is the cache daemon running?</p>`; return; }
  const tones = S.ov.tones[S.crystal] || [];
  if (!tones.length) { grid.innerHTML = `<p class="muted">no tones for ${S.crystal}</p>`; return; }
  grid.innerHTML = tones.map((t) =>
    `<figure><img alt="${esc(t.tone)}" src="${plotUrl(t.tone)}"></figure>`).join("");
  // a day is drawn only where it is cached; the daemon caches only the last 2 closed days, the others by hand
  const all = Object.values(S.ov.tones).flat();
  const nCached = (j) => all.filter((t) => t.cached[j]).length;
  const none = [], partial = [], filling = [];
  S.ov.days.forEach((d, j) => {
    const n = nCached(j);
    if (n === all.length) return;
    if (S.defaultDays.includes(d.name)) filling.push(d);
    else (n ? partial : none).push(Object.assign({ n }, d));
  });
  const how = "tick them and press <em>Add selected to cache</em>, ~4 min per day";
  $("ov-info").innerHTML = `${tones.length} tones of ${S.crystal}, ${S.ov.days.length - none.length} day(s)` +
    (none.length ? `; <b>not in the cache, not shown: ${none.map((d) => esc(d.date)).join(", ")}</b>` : "") +
    (partial.length ? `; <b>partly cached: ${partial.map((d) => `${esc(d.date)} (${d.n}/${all.length} tones)`).join(", ")}</b>` : "") +
    (none.length || partial.length ? ` (${how})` : "") +
    (filling.length ? `; the daemon is caching ${filling.map((d) => esc(d.date)).join(", ")} (the page reloads every 5 min)` : "");
}

TABS.overview = { macro: "dq", crystalChanged: renderGrid, unitsChanged: renderGrid };

// ------------------------------------------------------------ Add to cache (the ticked days, everything the daemon computes)
let CACHE_RUNNER;
async function addToCache() {
  const names = [...document.querySelectorAll("#days input:checked")].map((i) => i.value);
  const host = $("cache-job");
  host.classList.add("on");
  if (!names.length) { CACHE_RUNNER.msgEl.textContent = "tick at least one day"; return; }
  $("btn-cache").disabled = true;
  CACHE_RUNNER.msgEl.textContent = "starting…";
  try {
    const st = await CACHE_RUNNER.run({ files: names.join(",") }, true);
    if (!st) return;
    await loadDays();
    if (names.some((n) => S.shown.includes(n))) { S.refresh++; await loadOverview(); }
  } finally {
    $("btn-cache").disabled = false;
  }
}

// ------------------------------------------------------------ Analysis: period and Summary
async function enterAnalysis() {
  if (!S.period) {
    const d = await api("/api/period/default");
    S.period = { from: d.from, to: d.to };
  }
  $("per-from").value = S.period.from;
  $("per-to").value = S.period.to;
  await applyPeriod(false);
}

async function applyPeriod(fromInputs = true) {
  if (fromInputs) {
    const from = $("per-from").value.trim(), to = $("per-to").value.trim();
    if (!TIME_RE.test(from) || !TIME_RE.test(to)) { $("per-info").textContent = "format: YYYY-MM-DD HH:MM"; return; }
    S.period = { from, to };
  }
  writeHash();
  try {
    S.periodInfo = await api(`/api/period/info?${periodQuery()}`);
    $("per-info").textContent = `${S.periodInfo.hours.toFixed(1)} h, ${S.periodInfo.files.length} file(s)`;
  } catch (e) {
    S.periodInfo = null;
    $("per-info").textContent = e.message;
    renderBanner();
    return;
  }
  renderBanner();
  periodChanged();
}

function periodChanged() {        // period or OF config changed: the Summary, then the open tab
  for (const t of Object.values(TABS)) if (t.periodChanged) t.periodChanged();
  summary(true);
  const t = TABS[S.sub.an];
  if (S.macro === "an" && t.enter && S.sub.an !== "summary") t.enter();
}

const periodParams = () => ({ from: S.period.from, to: S.period.to, ...(S.cfg ? { cfg: S.cfg } : {}) });
const periodQuery = () => new URLSearchParams(periodParams()).toString();

let SUM_RUNNER;
const sumListeners = [];          // called with the Summary result (Rayleigh, Event "loudest")

// start: ask the server to compute (it returns the stored result if this period was done already)
async function summary(start) {
  if (!S.periodInfo) return;
  S.sum = null;
  S.sumJob = null;
  renderSummary();
  sumListeners.forEach((f) => f());
  const st = await SUM_RUNNER.run(periodParams(), start);
  if (!st) return;
  S.sum = st.result;
  S.sumJob = st.id;
  renderSummary();
  sumListeners.forEach((f) => f());
}

function sumThresholds() {
  return {
    thr: parseFloat($("sum-snr").value) || 5,
    x: Math.max(parseFloat($("sum-x").value) || 1.3, 1.0001),
    pMax: parseFloat($("sum-p").value),
  };
}

function isFlag(r, p, x, pMax) {     // = analysis.gaussianity.is_flag
  return r !== null && (r > x || r < 1 / x) && p !== null && p < pMax;
}

function renderSummary() {
  const tab = $("sum-table");
  const res = S.sum;
  if (!res) { tab.innerHTML = ""; $("sum-info").textContent = ""; return; }
  const { thr, x, pMax } = sumThresholds();
  let h = `<thead><tr><th>tone</th><th>raw tail 3σ<br>obs / exp</th><th>raw tail 5σ<br>obs / exp (counts)</th>
    <th>filtered tail 3σ<br>obs / exp</th><th>filtered tail 5σ<br>obs / exp (counts)</th>
    <th>OF: signal with SNR &gt; ${thr}</th></tr></thead><tbody>`;
  let nFlag = 0, lastG = null;
  for (const d of res.rows) {
    if (d.crystal !== lastG) { h += `<tr class="sep"><td colspan="6">${esc(d.crystal)}</td></tr>`; lastG = d.crystal; }
    h += `<tr><td class="tone">${esc(d.tone)}</td>`;
    for (const [dist, k] of [["raw", "3"], ["raw", "5"], ["filt", "3"], ["filt", "5"]]) {
      const q = d[dist], v = q["r" + k], pv = q["p" + k];
      if (v === null) { h += `<td class="nodata">no data</td>`; continue; }
      let txt = v.toFixed(2);
      if (k === "5") txt += `   (${Math.round(q.c5)} / ${Math.round(q.e5)})`;
      if (dist === "filt" && pv !== null) txt += `   p ${pv.toExponential(0)}`;
      const bad = dist === "filt" && isFlag(v, pv, x, pMax);
      nFlag += bad;
      h += `<td class="${bad ? "red" : dist === "raw" ? "raw" : ""}">${txt}</td>`;
    }
    const s = d.of_snr;
    const above = s.filter((v) => v > thr);
    if (!d.n) h += `<td class="l nodata">no data</td>`;
    else if (above.length) {
      nFlag += 1;
      const k = s.indexOf(Math.max(...s));
      h += `<td class="l red link" data-wall="${d.of_wall[k]}" title="open in the Event inspector">YES   ${above.length} event(s), max SNR ${s[k].toFixed(1)} at ${romeStamp(d.of_wall[k])}</td>`;
    } else if (s.length) {
      const k = s.indexOf(Math.max(...s));
      h += `<td class="l link" data-wall="${d.of_wall[k]}" title="open in the Event inspector">no   (max SNR ${s[k].toFixed(1)})</td>`;
    } else {
      h += `<td class="l">no</td>`;
    }
    h += "</tr>";
  }
  tab.innerHTML = h + "</tbody>";
  const hrs = res.rows.filter((d) => d.n).map((d) => d.hours);
  $("sum-info").textContent = `${res.from} → ${res.to},  files ${shortFiles(res.files)},  ` +
    `${(hrs.length ? Math.max(...hrs) : 0).toFixed(1)} h of data,  OF ${res.config ? "config " + res.config : "default"},  ` +
    `${nFlag} flagged cell(s);  computed ${res.computed}`;
}

TABS.summary = { macro: "an" };

// ------------------------------------------------------------ status, refresh
async function status() {
  try {
    const j = await api("/api/status");
    const jobs = j.jobs.map((x) => `${x.title}: ${x.state} ${x.done}/${x.total}`).join("; ");
    $("status").textContent = `cache daemon: ${j.daemon_last || "no log"}` + (jobs ? `   |   ${jobs}` : "");
  } catch (e) {
    $("status").textContent = `server not reachable (${e.message})`;
  }
}

async function autoRefresh() {
  try {
    const changed = await loadDays();
    if (!S.custom && changed) await showDays(S.defaultDays, false);
    else if (S.ov && S.ov.missing) { S.refresh++; await loadOverview(); }
  } finally {
    setTimeout(autoRefresh, AUTO_REFRESH_MS);
  }
}

function wire() {
  document.querySelectorAll("nav.macro button").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.macro)));
  document.querySelectorAll("nav.sub button").forEach((b) => b.addEventListener("click", () =>
    setTab(b.parentElement.dataset.macro, b.dataset.sub)));
  $("btn-show").onclick = () => {
    const names = [...document.querySelectorAll("#days input:checked")].map((i) => i.value);
    if (!names.length) { $("ov-info").textContent = "select at least one day"; return; }
    showDays(names, true);
  };
  $("btn-last2").onclick = () => showDays(S.defaultDays, false);
  $("btn-cache").onclick = () => addToCache();
  $("vphi").addEventListener("change", (e) => { if (e.target.dataset.crystal) vphiEdited(e.target); });
  $("btn-vphi-reset").onclick = () => { S.vphiOverride = {}; vphiChanged(); };
  document.addEventListener("change", (e) => {
    const el = e.target;
    if (el.type === "radio" && el.closest(".crystals") && !el.closest("[data-all]")) setCrystal(el.value);
  });
  document.querySelectorAll("input[name=units]").forEach((r) => r.addEventListener("change", () => {
    S.units = r.value;
    writeHash();
    for (const t of Object.values(TABS)) if (t.unitsChanged) t.unitsChanged();
  }));
  $("ov-zoom").addEventListener("change", () => {
    const z = parseFloat($("ov-zoom").value);
    if (z >= 0.5 && z <= 130) { S.zoom = z; renderGrid(); }
  });
  $("ov-centre").addEventListener("change", () => { S.centre = $("ov-centre").checked; renderGrid(); });
  $("btn-ov-reload").onclick = async () => { S.refresh++; await loadDays(); await loadOverview(); };
  $("btn-apply").onclick = () => applyPeriod(true);
  for (const id of ["per-from", "per-to"]) $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") applyPeriod(true); });
  $("btn-24h").onclick = async () => {
    const d = await api("/api/period/default");
    $("per-from").value = d.from; $("per-to").value = d.to;
    applyPeriod(true);
  };
  SUM_RUNNER = new JobRunner("summary", $("sum-job"));
  CACHE_RUNNER = new JobRunner("cache", $("cache-job"));
  $("btn-compute").onclick = () => summary(true);
  for (const id of ["sum-snr", "sum-x", "sum-p"]) $(id).addEventListener("change", () => {
    renderSummary();
    sumListeners.forEach((f) => f());
  });
  $("sum-table").addEventListener("click", (e) => {
    const td = e.target.closest("td[data-wall]");
    if (td) openEvent(parseFloat(td.dataset.wall));
  });
}

async function main() {
  readHash();
  document.querySelector(`input[name=units][value=${S.units}]`).checked = true;
  wire();
  for (const t of Object.values(TABS)) if (t.wire) t.wire();
  await loadDays();
  if (!S.custom) S.shown = S.defaultDays;
  renderDays();
  await loadOverview();
  await loadConfigs();
  await setTab(S.macro);
  status();
  setInterval(status, 30000);
  setTimeout(autoRefresh, AUTO_REFRESH_MS);
}

document.addEventListener("DOMContentLoaded", main);
// a link pasted in an open page (only the #... changes): start again from it (writeHash does not fire this)
window.addEventListener("hashchange", () => location.reload());
