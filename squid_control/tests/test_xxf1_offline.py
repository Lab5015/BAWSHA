"""Test offline del driver XXF-1 sulle catture USB di SQUIDViewer (nessun hardware).
Uso: python tests/test_xxf1_offline.py   (oppure pytest tests/)
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from squidctl.xxf1 import FIELDS, checksum, decode_dump, frame, parse_reply  # noqa: E402

DATI = ROOT / "captures"


def frames(path):
    for line in open(path):
        parts = re.split(r"\s+", line.strip())
        if len(parts) >= 3 and parts[1] in ("TX", "RX"):
            yield parts[1], parts[2].replace("<CR>", "")


def test_frame_examples():
    assert frame(1, "T", 8) == b"<01T829\r"
    assert frame(1, "c", 0, "005B0") == b"<01c0005B037\r"


def test_all_frames():
    ntx = nrx = 0
    for fn in ("cattura1_transcript.txt", "cattura2_transcript.txt"):
        for d, s in frames(DATI / fn):
            if d == "TX" and s.startswith("<"):
                ch, letter, sub, data = int(s[1:3], 16), s[3], int(s[4], 16), s[5:-2]
                assert frame(ch, letter, sub, data).decode().rstrip("\r") == s, s
                ntx += 1
            elif d == "RX":
                parse_reply(s)
                nrx += 1
    print(f"TX ricostruiti: {ntx}, RX con checksum valido: {nrx}")


def test_write_lengths():
    """Ogni scrittura della cattura 2 ha la lunghezza del campo corrispondente."""
    bylet = {}
    for k, (letter, sub, pos, n) in FIELDS.items():
        if letter:
            bylet[(letter, sub)] = (k, n)
    bad = []
    for d, s in frames(DATI / "cattura2_transcript.txt"):
        if d == "TX" and s.startswith("<") and int(s[4], 16) < 8 and s[3] not in "X":
            key = (s[3], int(s[4], 16))
            data = s[5:-2]
            if key not in bylet:
                bad.append(("campo ignoto", s))
            elif len(data) != bylet[key][1]:
                bad.append(("lunghezza", s, len(data), bylet[key]))
    for b in sorted(set(map(str, bad))):
        print("  ", b)
    return bad


def stp_values(path):
    vals = {}
    for line in open(path, encoding="latin-1"):
        p = line.rstrip("\n").split("\t")
        if len(p) >= 4:
            vals.setdefault(p[0].rstrip(":"), p[1:4])
    return vals


def test_decode_vs_stp():
    """Ultimi dump della cattura 2 (dopo il caricamento di preClaude.stp)."""
    last = {}
    prev_tx = None
    for d, s in frames(DATI / "cattura2_transcript.txt"):
        if d == "TX":
            prev_tx = s
        elif prev_tx and prev_tx[3:5] == "z8":
            last[int(prev_tx[1:3], 16)] = parse_reply(s)[1]
    stp = stp_values(DATI / "setup_examples" / "preClaude.stp")
    rows = [("Ib", "Ib_uA"), ("Vb", "Vb_uV"), ("Phib", "Phib_uA"), ("PhiX/Cal.Pulse", "PhiX_uA"),
            ("Mode", "mode"), ("Rf Amp", "Rf_amp_kOhm"), ("Rf FLL", "Rf_fll_kOhm"),
            ("Amp gain", "amp_gain"), ("Amp Bandw", "amp_bw")]
    for ch in (1, 2, 3):
        p = decode_dump(last[ch])
        print(f"ch{ch}: dump {len(last[ch])} cifre")
        for sname, key in rows:
            print(f"   {sname:15s} stp={stp[sname][ch-1]:12s} decodificato={p[key]}")
        print("   gen1:", p["gen1"], " on:", p["gen1_on"], "monitor:", p["gen_monitor_on"])


if __name__ == "__main__":
    test_frame_examples()
    test_all_frames()
    test_write_lengths()
    test_decode_vs_stp()
    print("checksum('|0') =", checksum("|0"))
