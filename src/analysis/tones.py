"""Tone naming: <crystal>_<harmonic><polarisation>[suffix], e.g. rk08_3A, tb_5B20."""
from __future__ import annotations

CRYSTALS = ("rk08", "rk27", "tb")
POLARISATIONS = {"A": "longitudinal", "B": "fast shear", "C": "slow shear"}


def parse_tone(name: str) -> dict:
    """Split a tone name like 'rk27_5B' into crystal, harmonic, polarisation, suffix."""
    crystal, _, rest = name.partition("_")
    if crystal not in CRYSTALS or not rest or not rest[0].isdigit():
        return {"crystal": crystal, "harmonic": None, "polarisation": None, "suffix": rest}
    i = 0
    while i < len(rest) and rest[i].isdigit():
        i += 1
    pol = rest[i] if i < len(rest) else None
    return {
        "crystal": crystal,
        "harmonic": int(rest[:i]),
        "polarisation": pol,
        "suffix": rest[i + 1:],
    }


def is_reference(name: str) -> bool:
    """True for the 'nada' reference tones (no resonance), skipped by the monitoring."""
    return name.startswith("nada")
