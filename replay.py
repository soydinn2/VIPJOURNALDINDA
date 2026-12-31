"""Putar ulang candle M5 dan tampilkan di tahap mana model berhenti.
Pakai: python replay.py xauusd_m5.csv   (kolom: time,open,high,low,close ; time = UTC ISO atau epoch)
"""
import csv, sys
from datetime import datetime, timezone
import model

def ms(v):
    if v.replace(".", "", 1).isdigit():
        return int(float(v) * (1000 if float(v) < 1e11 else 1))
    t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return int((t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp() * 1000)

with open(sys.argv[1], newline="") as f:
    rows = [{"t": ms(r["time"]), **{k[0]: float(r[k]) for k in ("open", "high", "low", "close")}}
            for r in csv.DictReader(f)]

last = None
for i in range(max(500, len(rows) - 576), len(rows) + 1):  # 2 hari terakhir
    sig, status = model.analyze(rows[:i], model.DEFAULT, rows[i - 1]["t"] + 300000)
    if status != last:
        print(datetime.fromtimestamp(rows[i - 1]["t"] / 1000, model.NY).strftime("%d/%m %H:%M NY"), status,
              f"entry {sig['entry']} sl {sig['sl']} tp {sig['tp1']}" if sig else "")
        last = status
