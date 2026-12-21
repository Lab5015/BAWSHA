import asyncio
import csv
import sys
import threading
import time
from qtics import Proteox
from datetime import datetime, timezone

utc_now = datetime.now(timezone.utc)

date = utc_now.strftime("%d%m%y_%H:%M:%S")

INTERVAL_S = 10
CSV_NAME = date
CSV_PATH = "/bauscia-nas/data/logMCtemp/" + CSV_NAME + ".csv"

_loop = None

def run(coro):
    return asyncio.run_coroutine_threadsafe(coro, _loop).result()

def connect():
    global _loop
    async def _connect():
        instrument = Proteox()
        await instrument.connect()
        return instrument
    _loop = asyncio.new_event_loop()
    threading.Thread(target=_loop.run_forever, daemon=True).start()
    return run(_connect())

def get_mixing_temperature(client):
    return run(client.get_MC_T())

def disconnect(client):
    run(client.close())
    _loop.call_soon_threadsafe(_loop.stop)

def main():
    client = connect()
    print("Connected to Proteox")
    try:
        with open(CSV_PATH, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["timestamp_epoch UTC", "mixing_chamber_K"])
            while True:
                timestamp = time.time()
                try:
                    temperature = get_mixing_temperature(client)
                    writer.writerow([f"{timestamp:.6f}", f"{temperature:.6f}"])
                    f.flush()
                    print(f"{timestamp:.3f}  {temperature:.6f} K")
                except Exception as exc:
                    print(f"Temperature read failed: {exc}", file=sys.stderr)
                time.sleep(INTERVAL_S)
    except KeyboardInterrupt:
        print("\nStopping logger...")
    finally:
        disconnect(client)
        print("Disconnected from Proteox")

if __name__ == "__main__":
    main()


