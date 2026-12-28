"""Gate the Podcast service using the device's current offroad state."""
import os
from pathlib import Path
import signal
import subprocess
import time

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.sunnypilot.system.drive_archive_power import offroad_service_available

ROOT = Path("/data/comma-podcast")
PERMIT = ROOT / "permit"
SERVICE = Path(__file__).resolve().parents[1] / "podcast/service.bash"


def main():
  params = Params()
  sm = messaging.SubMaster(["deviceState", "pandaStates"])
  ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
  running = False
  stopping = False
  next_start = 0

  def stop(*_):
    nonlocal stopping
    stopping = True

  signal.signal(signal.SIGINT, stop)
  signal.signal(signal.SIGTERM, stop)
  try:
    while not stopping:
      sm.update(500)
      if offroad_service_available(params, sm):
        now = time.monotonic()
        pending = PERMIT.with_suffix(".tmp")
        pending.write_text(str(now))
        os.replace(pending, PERMIT)
        if now >= next_start:
          next_start = now + 10
          running = subprocess.run(["bash", str(SERVICE), "start"], timeout=8).returncode == 0
      elif running or PERMIT.exists():
        PERMIT.unlink(missing_ok=True)
        subprocess.run(["bash", str(SERVICE), "stop"], timeout=8, check=True)
        running = False
        next_start = 0
  finally:
    PERMIT.unlink(missing_ok=True)
    if running:
      subprocess.run(["bash", str(SERVICE), "stop"], timeout=8)


if __name__ == "__main__":
  main()
