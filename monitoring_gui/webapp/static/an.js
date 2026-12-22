// BAW monitor: Analysis tabs besides the Summary table: OF config, Rayleigh, Filtered (OF), Event inspector.
"use strict";

// ============================================================ OF config (upload, choice)
let CONFIGS = [];
const CFG_LOAD = "load";            // the menu entry that asks for a file

async function loadConfigs() {
  try { CONFIGS = (await api("/api/ofconfig")).configs; } catch { CONFIGS = []; }
  if (S.cfg && !CONFIGS.some((c) => c.hash === S.cfg)) S.cfg = "";
  $("cfg-select").innerHTML = `<option value="">default (day fit / mode table)</option>` + CONFIGS.map((c) =>
    `<option value="${c.hash}">${esc(c.name)} (${c.tones.length} tone${c.tones.length === 1 ? "" : "s"}, ${c.hash})</option>`).join("") +
    `<option value="${CFG_LOAD}">load a config file…</option>`;
  $("cfg-select").value = S.cfg;
  $("cfg-load").classList.add("hidden");
}

function cfgLabel() {
  const c = CONFIGS.find((x) => x.hash === S.cfg);
  return c ? `config ${c.name} (${c.tones.join(", ")})` : "default (day fit / mode table)";
}

function setConfig(h) {
  S.cfg = h;
  $("cfg-select").value = h;
  $("cfg-load").classList.add("hidden");
  $("cfg-info").textContent = "";
  writeHash();
  renderBanner();
  if (S.periodInfo) periodChanged();
}

async function uploadConfig(file) {
  if (!file) return;
  $("cfg-info").innerHTML = `<span class="muted">checking ${esc(file.name)}…</span>`;
  try {
    const c = await api(`/api/ofconfig?name=${encodeURIComponent(file.name)}`, "POST", await file.arrayBuffer());
    await loadConfigs();
    setConfig(c.hash);
  } catch (e) {
    $("cfg-info").innerHTML = `<span class="bad">${esc(e.message)}</span>`;
  }
  $("cfg-file").value = "";
}

// ============================================================ Rayleigh (from the Summary job)
TABS.ray = {
  macro: "an",
  enter() { this.render(); },
  crystalChanged() { this.render(); },
  render() {
    if (S.macro !== "an" || S.sub.an !== "ray") return;
    const grid = $("ray-grid");
    if (!S.sum) { grid.innerHTML = `<p class="muted">waiting for the Summary of the period (bar above)</p>`; $("ray-buttons").innerHTML = ""; return; }
    const { x, pMax } = sumThresholds();
    const rows = S.sum.rows.filter((d) => d.crystal === S.crystal && d.n);
    grid.innerHTML = rows.length ? rows.map((d) => `<figure data-tone="${esc(d.tone)}" title="double-click: loudest raw samples">
      <img alt="${esc(d.tone)}" src="/plot/ray?${new URLSearchParams({ job: S.sumJob, tone: d.tone, ratio: x, p: pMax })}"></figure>`).join("")
      : `<p class="muted">no ${S.crystal} data in the period</p>`;
    $("ray-buttons").innerHTML = rows.map((d) => `<button data-tone="${esc(d.tone)}">${esc(d.tone)}</button>`).join(" ");
  },
  loud(tone) {
    const el = $("ray-loud");
    const url = `/plot/loud?${new URLSearchParams({ from: S.period.from, to: S.period.to, tone })}`;
    el.innerHTML = `<div class="bar"><b>${esc(tone)}</b>: loudest raw samples in the period <button>Close</button>
      <span class="muted">loading…</span></div><img alt="loudest samples of ${esc(tone)}">`;
    el.querySelector("button").onclick = () => { el.innerHTML = ""; };
    const img = el.querySelector("img"), msg = el.querySelector(".muted");
    img.onload = () => { msg.textContent = ""; };
    img.onerror = () => { img.remove(); msg.textContent = "no loud samples cached for this tone in the period (the daemon caches them per day)"; };
    img.src = url;
    el.scrollIntoView({ behavior: "smooth", block: "start" });
  },
  wire() {
    $("ray-grid").addEventListener("dblclick", (e) => { const f = e.target.closest("figure[data-tone]"); if (f) this.loud(f.dataset.tone); });
    $("ray-buttons").addEventListener("click", (e) => { const b = e.target.closest("button[data-tone]"); if (b) this.loud(b.dataset.tone); });
  },
};
sumListeners.push(() => TABS.ray.render());

// ============================================================ Filtered (OF)
const OF_SORTS = ["absolute time", "SNR", "tone", "mode family", "crystal"];
const OF = { crystal: "all", job: null, res: null, key: null, runner: null };

TABS.of = {
  macro: "an",
  async enter(start = true) {
    const p = periodParams(), key = JSON.stringify(p);
    if (key === OF.key && OF.res) { this.select(); return; }
    OF.key = key;
    OF.job = OF.res = null;
    $("of-grid").innerHTML = "";
    $("of-info").textContent = "";
    const st = await OF.runner.run(p, start);
    if (!st || JSON.stringify(periodParams()) !== key) return;
    OF.job = st.id;
    OF.res = st.result;
    this.select();
  },
  periodChanged() { OF.key = null; OF.res = null; },
  async select() {
    if (!OF.res) return;
    const q = new URLSearchParams({ job: OF.job, crystal: OF.crystal, thr: $("of-thr").value, nmax: $("of-max").value,
      sort: $("of-sort").value });
    let j;
    try { j = await api(`/api/of/select?${q}`); } catch (e) { $("of-info").textContent = e.message; return; }
    $("of-info").innerHTML = `${j.n_all} OF event(s) in the period (SNR &gt; 4, all tones${OF.res.cfg ? ", config " + esc(OF.res.cfg) : ""}); ` +
      `${OF.crystal === "all" ? "all crystals" : OF.crystal}: ${j.events.length} shown with SNR &gt; ${j.thr.toFixed(2)}` +
      (j.raised ? ` <b>(threshold raised from ${j.thr0} to show at most ${$("of-max").value})</b>` : "") +
      `. Click a panel: Event inspector at its time. Red titles: row-edge artefacts or LOUD.`;
    $("of-grid").innerHTML = j.events.length ? j.events.map((e) =>
      `<figure data-wall="${e.wall}" title="open in the Event inspector"><img alt="${esc(e.tone)} ${esc(e.when)}"
        src="/plot/ofevent?${new URLSearchParams({ job: OF.job, i: e.i, thr: j.thr })}"></figure>`).join("")
      : `<p class="muted">no event above the threshold</p>`;
  },
  wire() {
    OF.runner = new JobRunner("of", $("of-job"));
    $("of-sort").innerHTML = OF_SORTS.map((s) => `<option>${s}</option>`).join("");
    $("btn-of").onclick = () => { OF.key = null; this.enter(true); };
    for (const id of ["of-thr", "of-max", "of-sort"]) $(id).addEventListener("change", () => this.select());
    document.querySelector(".crystals[data-all]").addEventListener("change", (e) => {
      OF.crystal = e.target.value;
      this.select();
    });
    $("of-grid").addEventListener("click", (e) => {
      const f = e.target.closest("figure[data-wall]");
      if (f) openEvent(parseFloat(f.dataset.wall));
    });
  },
};

// ============================================================ Event inspector (interactive figure, WebAgg)
const PAGE_ID = Math.random().toString(36).slice(2, 10);
const EV = { wanted: null, time: null, job: null, res: null, vid: null, n: 0, fig: null, ws: null, state: null, width: 0 };

function openEvent(wall) {
  EV.wanted = romeIso(wall);
  setTab("an", "event");
}

function loudestOfPeriod() {
  if (!S.sum) return null;
  let best = null;
  for (const d of S.sum.rows) d.of_snr.forEach((s, k) => { if (!best || s > best.snr) best = { snr: s, wall: d.of_wall[k], tone: d.tone }; });
  return best;
}

function evShow() { return [...document.querySelectorAll(".ev-show:checked")].map((c) => c.value).join(","); }
function evWidth() { return Math.max(600, Math.min(4000, Math.floor($("ev-figure").clientWidth - 12))); }

TABS.event = {
  macro: "an",
  enter() {
    if (EV.wanted) {
      $("ev-time").value = EV.wanted;
      EV.wanted = null;
      this.show();
      return;
    }
    if (EV.res || $("ev-time").value.trim()) return;
    const b = loudestOfPeriod();          // nothing asked yet: the loudest OF event of the period
    if (b) { $("ev-time").value = romeIso(b.wall); $("ev-info").textContent = `loudest OF event of the period: ${b.tone}, SNR ${b.snr.toFixed(1)}`; this.show(); }
    else $("ev-info").textContent = S.sum ? "no OF event in the period: type a time" : "waiting for the Summary to pick the loudest event…";
  },

  async show() {
    const t = $("ev-time").value.trim();
    if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(t)) { $("ev-info").textContent = "format: YYYY-MM-DD HH:MM:SS[.fff] (Rome)"; return; }
    EV.time = t;
    writeHash();
    const p = { t, pre: $("ev-pre").value, post: $("ev-post").value, ...(S.cfg ? { cfg: S.cfg } : {}) };
    $("ev-info").textContent = "";
    const st = await EV.runner.run(p, true);
    if (!st || EV.time !== t) return;
    EV.job = st.id;
    EV.res = st.result;
    const r = EV.res;
    $("ev-info").textContent = r.n_tones ? "" : "no readable data at this time (today's file, or not in the data)";
    this.renderCrystals(r.default_crystal);
    await this.newView();
  },

  renderCrystals(cur) {
    const r = EV.res, hit = (EV.state && EV.state.n_hit) || {};
    if (!r) { $("ev-crystals").innerHTML = ""; return; }
    $("ev-crystals").innerHTML = r.groups.map((g) => {
      const mx = Math.max(...Object.entries(r.peaks).filter(([k]) => groupOf(k) === g).map(([, v]) => v));
      return `<label><input type="radio" name="ev-crystal" value="${g}" ${g === cur ? "checked" : ""}> ${g}
        <span class="muted">(max ${mx.toFixed(1)}${hit[g] ? `, <b class="bad">${hit[g]} &gt; thr</b>` : ""})</span></label>`;
    }).join("");
  },

  viewParams() {
    const c = document.querySelector("input[name=ev-crystal]:checked");
    return new URLSearchParams({ job: EV.job, vid: EV.vid, show: evShow(), map: $("ev-map").checked ? "1" : "0",
      thr: $("ev-thr").value, width: evWidth(), ...(c ? { crystal: c.value } : {}) });
  },

  async newView() {                      // a new server figure (one per event job) and its websocket
    if (EV.ws) { try { EV.ws.close(); } catch { /* closed already */ } }
    EV.ws = EV.fig = null;
    const host = $("ev-figure");
    host.innerHTML = "";
    EV.vid = `${PAGE_ID}-${++EV.n}`;
    EV.width = evWidth();
    try { EV.state = await api(`/api/event/view?${this.viewParams()}`, "POST"); } catch (e) { $("ev-info").textContent = e.message; return; }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new (mpl.get_websocket_type())(`${proto}://${location.host}/ws/${EV.vid}`);
    const fig = new mpl.figure(EV.vid, ws, (figure, format) => window.open(`/fig/${figure.id}/download.${format}`, "_blank"), host);
    fig.handle_bawstate = (_f, msg) => this.stateArrived(msg.state);
    const bar = host.querySelector(".mpl-toolbar");       // toolbar on top (sticky): the figure is tall
    if (bar) host.prepend(bar);
    const vid = EV.vid;
    ws.addEventListener("close", () => {
      if (EV.vid === vid) $("ev-info").textContent = "connection to the figure closed (server restarted or view idle): press Show";
    });
    EV.ws = ws;
    EV.fig = fig;
    this.stateArrived(EV.state);
  },

  async update() {                       // display options: the server redraws, frames come by the websocket
    if (!EV.job || !EV.vid) return;
    EV.width = evWidth();
    try { this.stateArrived(await api(`/api/event/view?${this.viewParams()}`, "POST")); } catch (e) {
      $("ev-info").textContent = e.message;
      if (/not available/.test(e.message)) { EV.job = null; }
    }
  },

  stateArrived(st) {
    if (!st || st.vid !== EV.vid) return;
    EV.state = st;
    $("ev-sel").textContent = st.sel || "–";
    this.renderCrystals(st.crystal);
  },

  exportUrl(kind) {
    return `/api/event/export?${new URLSearchParams({ job: EV.job, name: EV.state && EV.state.sel || "", kind,
      thr: $("ev-thr").value, show: evShow() })}`;
  },

  async download(url) {                  // a check first, so that errors show here and not as a JSON page
    const r = await fetch(url, { method: "GET" });
    if (!r.ok) { let m = r.statusText; try { m = (await r.json()).error; } catch { /* not JSON */ } $("ev-info").textContent = m; return; }
    const name = (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "") || [])[1] || "export";
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await r.blob());
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  },

  wire() {
    EV.runner = new JobRunner("event", $("ev-job"));
    $("btn-ev").onclick = () => this.show();
    $("ev-time").addEventListener("keydown", (e) => { if (e.key === "Enter") this.show(); });
    $("btn-ev-loud").onclick = () => {
      const b = loudestOfPeriod();
      if (!b) { $("ev-info").textContent = "no OF event in the period (or the Summary is not computed yet)"; return; }
      $("ev-time").value = romeIso(b.wall);
      this.show();
    };
    $("ev-crystals").addEventListener("change", () => this.update());
    document.querySelectorAll(".ev-show").forEach((c) => c.addEventListener("change", () => this.update()));
    $("ev-map").addEventListener("change", () => this.update());
    $("ev-thr").addEventListener("change", () => this.update());
    $("btn-ev-png").onclick = () => (EV.job ? this.download(this.exportUrl("png")) : null);
    $("btn-ev-txt").onclick = () => (EV.job ? this.download(this.exportUrl("txt")) : null);
    $("btn-ev-zip").onclick = () => (EV.job ? this.download(`/api/event/zip?${new URLSearchParams({ job: EV.job, vid: EV.vid,
      thr: $("ev-thr").value, show: evShow() })}`) : null);
    let timer = null;
    window.addEventListener("resize", () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (S.macro === "an" && S.sub.an === "event" && EV.job && Math.abs(evWidth() - EV.width) > 60) this.update();
      }, 600);
    });
  },
};
sumListeners.push(() => { if (S.macro === "an" && S.sub.an === "event" && S.sum && !EV.res && !$("ev-time").value.trim()) TABS.event.enter(); });

// OF config controls
TABS.cfg = {
  macro: "an",
  wire() {
    $("cfg-select").addEventListener("change", () => {
      const v = $("cfg-select").value;
      if (v !== CFG_LOAD) { setConfig(v); return; }
      $("cfg-load").classList.remove("hidden");    // the file format, and the button to choose it
      $("cfg-info").textContent = "";
    });
    $("cfg-file").addEventListener("change", () => uploadConfig($("cfg-file").files[0]));
  },
};

window.BAW = { S, EV, OF, TABS };          // for the browser console (debugging)
