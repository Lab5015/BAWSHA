// BAW monitor: Data-quality tabs besides the Overview (PSD, Fit results, Coverage & timing, RMS, Spectrogram).
// Each one is a job on the days shown (left panel); the pictures are drawn by the server from the finished
// job with the display options of the page. On cached days a tab computes by itself when opened
// (a fraction of a second); with days not cached yet it waits for its button (the raw files are read).
"use strict";

const allCached = () => !!S.ov && S.shown.length > 0 && !S.ov.missing;
const num = (id) => $(id).value;
const chk = (id) => ($(id).checked ? "1" : "0");

// generic: one job per tab, its last finished status kept with the inputs it was computed for
function dqTab(kind, opts) {
  const T = {
    macro: "dq", kind, job: null, res: null, key: null,
    params: opts.params,
    async compute(start) {
      const p = T.params();
      const key = JSON.stringify(p);
      if (!start && key === T.key && T.res) { opts.render(T); return; }   // already shown
      T.key = key;
      T.job = T.res = null;
      opts.render(T);
      const st = await T.runner.run(p, start);
      if (!st || JSON.stringify(T.params()) !== key) return;
      T.job = st.id;
      T.res = st.result;
      opts.render(T);
    },
    async enter() {
      if (!S.shown.length) return;
      if (opts.before) await opts.before(T);
      const p = T.params();
      if (JSON.stringify(p) === T.key && T.res) { opts.render(T); return; }
      // look first; start by itself only on cached data
      T.key = null;
      const st = await T.runner.run(p, false);
      if (st) { T.key = JSON.stringify(p); T.job = st.id; T.res = st.result; opts.render(T); return; }
      if (T.runner.msgEl.textContent.startsWith("not computed") && (opts.auto ? opts.auto() : allCached())) T.compute(true);
      else { T.job = T.res = null; opts.render(T); }
    },
    daysChanged() { T.key = null; T.job = T.res = null; },
    crystalChanged: () => opts.render(T),
    unitsChanged: () => opts.render(T),
    wire() {
      T.runner = new JobRunner(kind, $(`${opts.prefix}-job`));
      $(`btn-${opts.prefix}`).onclick = () => T.compute(true);
      for (const id of opts.display || []) $(id).addEventListener("change", () => opts.render(T));
      if (opts.wire) opts.wire(T);
    },
  };
  return T;
}

function imgGrid(el, tones, url, empty) {
  el.innerHTML = tones.length ? tones.map((t) => `<figure><img alt="${esc(t)}" src="${url(t)}"></figure>`).join("")
    : `<p class="muted">${esc(empty)}</p>`;
}

// ============================================================ PSD
async function psdSpan() {
  if (!S.shown.length) return;
  try {
    const j = await api(`/api/span?${new URLSearchParams({ files: filesParam(), hours: num("psd-hours") })}`);
    const sel = $("psd-idx"), old = sel.value;
    sel.innerHTML = j.labels.map((l, k) => `<option value="${k}">#${k}: ${esc(l)}</option>`).join("");
    if (old && old < j.labels.length) sel.value = old;
    $("psd-span").textContent = `days shown: ${j.from} → ${j.to}, ${j.hours.toFixed(1)} h, ${j.n_chunks} chunk(s)`;
  } catch (e) {
    $("psd-span").textContent = e.message;
  }
}

TABS.psd = dqTab("psd", {
  prefix: "psd",
  params: () => ({
    files: filesParam(), mode: document.querySelector("input[name=psd-mode]:checked").value,
    hours: num("psd-hours"), idx: num("psd-idx") || 0, overlay: chk("psd-overlay"),
    nblocks: num("psd-nblocks"), fit: chk("psd-fit"), fithz: num("psd-fithz"),
  }),
  auto: () => allCached() && num("psd-nblocks") === "1",
  before: psdSpan,
  display: ["psd-zoom", "psd-zoomhz", "psd-logy"],
  render(T) {
    const grid = $("psd-grid");
    if (!T.res) { grid.innerHTML = ""; $("psd-info").textContent = ""; return; }
    const tones = T.res.tones[S.crystal] || [];
    imgGrid(grid, tones, (t) => `/plot/psd?${vphiParams(new URLSearchParams({
      job: T.job, tone: t, zoom: chk("psd-zoom"), zoomhz: num("psd-zoomhz"), logy: chk("psd-logy"), units: S.units }))}`,
    `no ${S.crystal} tones`);
    $("psd-info").textContent = `${shortFiles(T.res.files)}; window(s): ${T.res.labels.length > 3
      ? T.res.labels.length + " chunks" : T.res.labels.join(", ")}; Welch ${T.res.nblocks} block(s)` +
      (T.res.fitted ? "; fits in Fit results" : "");
    if (TABS.fits) TABS.fits.stale = true;
  },
  wire(T) {
    const span = () => { psdSpan(); };
    $("psd-hours").addEventListener("change", span);
    // the inputs of the computation: show that the pictures are of the previous ones
    for (const id of ["psd-hours", "psd-idx", "psd-overlay", "psd-nblocks", "psd-fit", "psd-fithz"])
      $(id).addEventListener("change", () => { T.runner.msgEl.textContent = "settings changed: press Compute PSD"; });
    document.querySelectorAll("input[name=psd-mode]").forEach((r) => r.addEventListener("change", () => {
      T.runner.msgEl.textContent = "settings changed: press Compute PSD";
    }));
  },
});

// ============================================================ Fit results (of the last PSD)
const fmt = (v, d = 3) => (v === null || v === undefined ? "–" : Math.abs(v) >= 1e4 || (Math.abs(v) < 1e-3 && v !== 0)
  ? v.toExponential(d - 1) : v.toFixed(d));

TABS.fits = {
  macro: "dq",
  async enter() {
    const P = TABS.psd;
    const tab = $("fits-table"), img = $("fits-img");
    if (!P.res) {
      tab.innerHTML = ""; img.innerHTML = "";
      $("fits-info").textContent = "compute the PSD first (PSD tab, with the Lorentzian fit)";
      if (allCached() && S.shown.length) { await P.enter(); if (P.res) this.enter(); }
      return;
    }
    if (!P.res.fitted) {
      tab.innerHTML = ""; img.innerHTML = "";
      $("fits-info").textContent = "the last PSD was computed without the Lorentzian fit";
      return;
    }
    $("fits-info").textContent = `PSD of ${shortFiles(P.res.files)}; windows: ${P.res.labels.join(", ")}`;
    let j;
    try {
      j = await api(`/api/psd/fits?${vphiParams(new URLSearchParams({ job: P.job, crystal: S.crystal }))}`);
    } catch (e) { $("fits-info").textContent = e.message; return; }
    tab.innerHTML = `<thead><tr><th>tone</th><th>window</th><th>fc (Hz)</th><th>Γ HWHM (Hz)</th><th>± (Hz)</th>
      <th>height A² (V²/Hz)</th><th>bg² (V²/Hz)</th><th>bg (µΦ0/√Hz)</th><th>V<sub>Φ</sub> (V/Φ0)</th><th>Q</th><th>± Q</th>
      <th>χ²/ndof</th><th>valid</th></tr></thead><tbody>` + j.rows.map((r) =>
      `<tr class="${r.bad ? "badrow" : ""}"><td class="tone">${esc(r.tone)}</td><td class="l">${esc(r.window)}</td>
        <td>${fmt(r.fc, 4)}</td><td>${fmt(r.Gamma, 4)}</td><td>${fmt(r.dGamma, 3)}</td><td>${fmt(r.A2, 3)}</td>
        <td>${fmt(r.bg2, 3)}</td><td>${fmt(r.bg_flux, 3)}</td><td>${fmt(r.vphi, 3)}</td><td>${fmt(r.Q, 3)}</td>
        <td>${fmt(r.dQ, 2)}</td><td>${fmt(r.chi2, 2)}</td><td>${r.valid ? "yes" : "NO"}</td></tr>`).join("") + "</tbody>";
    if (!j.rows.length) tab.innerHTML = `<tbody><tr><td class="l nodata">no fit for ${esc(S.crystal)}</td></tr></tbody>`;
    img.innerHTML = j.rows.length ? `<img alt="fit parameters" src="/plot/fitparams?${new URLSearchParams({ job: P.job, crystal: S.crystal })}">` : "";
  },
  crystalChanged() { this.enter(); },
  unitsChanged() { if (S.sub.dq === "fits") this.enter(); },
};

// ============================================================ Coverage & timing
TABS.coverage = dqTab("coverage", {
  prefix: "cov",
  params: () => ({ files: filesParam(), all: chk("cov-all") }),
  auto: () => !!S.ov && S.ov.days.every((d) => d.timing !== null) && !$("cov-all").checked,
  render(T) {
    const tab = $("cov-table"), img = $("cov-img");
    if (!T.res) { tab.innerHTML = ""; img.innerHTML = ""; $("cov-info").textContent = ""; return; }
    const r = T.res;
    $("cov-info").innerHTML = `${r.rows.length} file(s); ` + (r.n_bad ? `<span class="bad">${r.n_bad} with problems</span>` : "all OK") +
      r.errors.map((e) => `<br><span class="bad">${esc(e.file)}: ${esc(e.error)}</span>`).join("");
    const cols = [["file", "file"], ["start", "start (Rome)"], ["stop", "stop (Rome)"], ["hours", "hours"],
      ["n_blocks", "blocks"], ["missing_counter", "missing (counter)"], ["missing_t0", "missing (t0)"],
      ["partial", "partial steps"], ["duplicates", "duplicates"], ["backward", "backward"],
      ["tones_differ", "tones differ"], ["gap_prev_min", "gap from previous (min)"], ["ok", "OK"]];
    tab.innerHTML = `<thead><tr>${cols.map(([, h]) => `<th>${h}</th>`).join("")}</tr></thead><tbody>` +
      r.rows.map((row) => `<tr class="${row.ok ? "" : "badrow"}">${cols.map(([k]) => {
        const v = row[k];
        const txt = k === "ok" ? (v ? "yes" : "NO") : typeof v === "number" ? (k === "hours" || k === "gap_prev_min" ? v.toFixed(2) : v) : v ?? "–";
        return `<td class="${k === "file" || k === "start" || k === "stop" ? "l" : ""}">${esc(txt)}</td>`;
      }).join("")}</tr>`).join("") + "</tbody>";
    img.innerHTML = `<img alt="coverage" src="/plot/coverage?job=${T.job}">`;
  },
  wire(T) { $("cov-all").addEventListener("change", () => T.enter()); },
});

// ============================================================ RMS
TABS.rms = dqTab("rms", {
  prefix: "rms",
  params: () => ({ files: filesParam() }),
  display: ["rms-thr", "rms-win"],
  async render(T) {
    const img = $("rms-img");
    if (!T.res) { img.innerHTML = ""; $("rms-info").textContent = ""; return; }
    const q = new URLSearchParams({ job: T.job, crystal: S.crystal, thr: num("rms-thr"), win: num("rms-win") });
    img.innerHTML = `<img alt="RMS" src="/plot/rms?${q}">`;
    try {
      q.set("info", "1");
      const j = await api(`/plot/rms?${q}`);
      $("rms-info").innerHTML = j.events ? `<span class="bad">${j.events} event(s): ${esc(j.bad.join(", "))}</span>`
        : `${S.crystal}: no steps or spikes`;
    } catch (e) { $("rms-info").textContent = e.message; }
  },
});

// ============================================================ Spectrogram
function specTones() {
  const sel = $("spec-tone"), old = sel.value;
  const tones = GROUPS.flatMap((g) => ((S.ov && S.ov.tones[g]) || []).map((t) => t.tone));
  sel.innerHTML = `<option value="all">all</option>` + tones.map((t) => `<option>${esc(t)}</option>`).join("");
  sel.value = tones.includes(old) ? old : "all";
}

TABS.spec = dqTab("spec", {
  prefix: "spec",
  params: () => ({ files: filesParam(), tone: num("spec-tone"), slice: num("spec-slice"), fmin: num("spec-fmin"),
    fmax: num("spec-fmax") }),
  auto: () => allCached() && Number(num("spec-slice")) % 60 === 0,
  before: async () => specTones(),
  display: ["spec-only", "spec-half", "spec-rel", "spec-centre"],
  render(T) {
    const grid = $("spec-grid");
    if (!T.res) { grid.innerHTML = ""; $("spec-info").textContent = ""; return; }
    const tones = T.res.one ? Object.values(T.res.tones).flat() : T.res.tones[S.crystal] || [];
    grid.classList.toggle("one", T.res.one);
    imgGrid(grid, tones, (t) => `/plot/spec?${new URLSearchParams({ job: T.job, tone: t, only: chk("spec-only"),
      half: num("spec-half"), rel: chk("spec-rel"), centre: chk("spec-centre") })}`, `no ${S.crystal} tones`);
    $("spec-info").textContent = `${shortFiles(T.res.files)}; slices of ${T.res.nsl} block(s)`;
  },
  wire(T) {
    for (const id of ["spec-tone", "spec-slice", "spec-fmin", "spec-fmax"])
      $(id).addEventListener("change", () => { T.runner.msgEl.textContent = "settings changed: press Compute spectrogram"; });
  },
});
