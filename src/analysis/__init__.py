"""Analysis of the daily .gw files of the BAW crystals (monitoring and event search).

Modules
-------
tones        tone names: crystal, harmonic, polarisation
psd          Welch spectra (V^2/Hz, two-sided), noise spectrum J for the optimum filter,
             PSDs over time windows and files, spectrograms
linefit      Lorentzian fit of a resonance line in a PSD
of           optimum filter for ring-downs (built on process.filters.OF), SNR, events
gaussianity  Rayleigh checks of the raw z = I + jQ
rms          per-block RMS, steps and spikes
timing       block timestamp / counter continuity
modes        mode table (f_if, linewidth, tau) from temperature scans
coinc        all tones around optimum-filter triggers

Data are read with rw.gw_handler.GwReader. Functions that take file paths open only closed
files (rw.gw_handler.open_closed): never today's file nor one modified in the last 5 minutes.
Ported from the BAW monitor GUI (repo sloppate, gui/src, commit 391a55c).
"""
