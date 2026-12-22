"""BAW monitor web app: the pages of the monitor, served by tornado, on top of bawmon (cache,
period analysis, cryostat, event) and the BAWSHA library `analysis`.

Modules
-------
server      tornado application, API and launcher (python -m webapp.server)
overview    Overview tab (Data quality): one PNG per tone from the cached features
dq          PSD, Fit results, Coverage & timing, RMS, Spectrogram tabs (Data quality)
summary     Summary table (Analysis): tails and OF events of every tone over a period
an_tabs     Rayleigh and Filtered (OF) tabs (Analysis)
event_tab   Event inspector (Analysis): every tone around an instant, interactive figure, export
webagg      interactive matplotlib figures in the page (WebAgg over the server's websocket)
banner      cryostat temperatures (Grafana) of the banner
ofconfig    optimum-filter config files uploaded from the page
jobs        shared in-memory LRU and background jobs with progress (one result for everybody)
common      colours, crystal groups, PNG helper, matplotlib lock
timeaxis    time axis with compressed gaps between days (from the GUI)
static/     the page: index.html, app.js, dq.js, an.js, style.css (no external libraries; mpl.js
            is served from matplotlib)
"""
