"""Supervise the installed V15 worker while parked on unmetered Wi-Fi."""
import os
from pathlib import Path
import signal
import subprocess
import time

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params

ROOT = Path("/data/comma-archive")
SERVICE = ROOT / "app/archive/v15/service.bash"
PERMIT = ROOT / "state/managed-permit"


def main():
  params = Params()
  sm = messaging.SubMaster(["deviceState", "pandaStates"])
  running = False
  stopping = False

  def stop(*_):
    nonlocal stopping
    stopping = True

  signal.signal(signal.SIGINT, stop)
  signal.signal(signal.SIGTERM, stop)
  try:
    while not stopping:
      sm.update(500)
      device = sm["deviceState"]
      ignition = any(p.ignitionLine or p.ignitionCan for p in sm["pandaStates"])
      allowed = (params.get_bool("DriveArchiveEnabled") and params.get_bool("IsOffroad")
                 and sm.all_checks(["deviceState", "pandaStates"]) and not ignition and not device.started
                 and str(device.networkType) == "wifi" and not device.networkMetered
                 and (ROOT / "state/youtube-auth.json").is_file())
      if allowed:
        temp = PERMIT.with_suffix(".tmp")
        temp.write_text(f"{time.monotonic()}\n")
        os.replace(temp, PERMIT)
        if not running:
          running = subprocess.run([str(SERVICE), "managed-start"], timeout=15).returncode == 0
          if not running:
            time.sleep(2)
      else:
        PERMIT.unlink(missing_ok=True)
        if running:
          subprocess.run([str(SERVICE), "stop"], timeout=15, check=True)
          running = False
  finally:
    PERMIT.unlink(missing_ok=True)
    if running:
      subprocess.run([str(SERVICE), "stop"], timeout=15)


if __name__ == "__main__":
  main()
