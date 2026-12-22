from datetime import datetime
import subprocess
import sys
import time

RUN_HOUR = 18
RUN_MINUTE = 30
SCRIPTS = ["ingest.py", "clean.py", "analyze.py", "forecast.py"]


def run_all():
  print(f"[{datetime.now().isoformat()}] Starting daily pipeline refresh...")
  for s in SCRIPTS:
    res = subprocess.run([sys.executable, f"src/{s}"], capture_output=True, text=True)
    if res.returncode != 0:
      print(f"[ERROR] {s} failed:\n{res.stderr}")
      return
    print(f"[OK] {s} completed.")
  print(f"[{datetime.now().isoformat()}] Daily refresh finished.")


if __name__ == "__main__":
  print(f"Scheduler active. Waiting for daily run at {RUN_HOUR:02d}:{RUN_MINUTE:02d}...")
  last_run_date = None
  while True:
    now = datetime.now()
    if now.hour == RUN_HOUR and now.minute == RUN_MINUTE and last_run_date != now.date():
      run_all()
      last_run_date = now.date()
    time.sleep(30)