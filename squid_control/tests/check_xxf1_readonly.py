"""Primo contatto con l'elettronica: SOLO letture (T8, z8, x8..xF) sui 3 canali.
Uso: /home/installs/bawenv/bin/python tests/check_xxf1_readonly.py [/dev/ttyUSB0]
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from squidctl.xxf1 import XXF1, decode_dump  # noqa: E402

port = sys.argv[1] if len(sys.argv) > 1 else None
with XXF1(port) as e:
    print("porta:", e.port_name)
    for ch in e.CHANNELS:
        print(f"\n=== canale {ch} ===")
        print("ident:", e.ident(ch))
        d = e.dump(ch)
        print(f"dump ({len(d)} cifre): {d}")
        p = decode_dump(d)
        print(json.dumps({k: v for k, v in p.items() if k not in ("a_bits",)}, indent=1))
        print("adc:", e.adc(ch, which=("x8", "x9", "xA", "xB", "xC", "xD", "xE", "xF")))
    print("\nultimi frame:")
    for t, tx, rx in e.log[-6:]:
        print(f"  {tx:14s} -> {rx}")
