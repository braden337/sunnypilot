"""Supervise the installed V15 worker while offroad on 5 V and unmetered Wi-Fi."""
import os
from pathlib import Path
import signal
import subprocess
import time

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params

from openpilot.sunnypilot.system.drive_archive_auth import AUTH, STATE, archive_enabled
from openpilot.sunnypilot.system.drive_archive_power import on_bench_power

SERVICE = Path(__file__).resolve().parents[1] / "drive_archive_bundle/archive/v15/service.bash"
PERMIT = STATE / "managed-permit"


def main():
  params = Params()
  sm = messaging.SubMaster(["deviceState", "pandaStates"])
  STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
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
      available = (params.get_bool("IsOffroad")
                 and sm.all_checks(["deviceState", "pandaStates"]) and not ignition and not device.started
                 and str(device.networkType) == "wifi" and not device.networkMetered
                 and on_bench_power())
      if available and archive_enabled() and AUTH.is_file():
        temp = PERMIT.with_suffix(".tmp")
        temp.write_text(f"{time.monotonic()}\n")
        os.replace(temp, PERMIT)
      else:
        PERMIT.unlink(missing_ok=True)
      if available:
        if not running:
          running = subprocess.run([str(SERVICE), "managed-start"], timeout=15).returncode == 0
          if not running:
            time.sleep(2)
      elif running:
        subprocess.run([str(SERVICE), "stop"], timeout=15, check=True)
        running = False
  finally:
    PERMIT.unlink(missing_ok=True)
    if running:
      subprocess.run([str(SERVICE), "stop"], timeout=15)


if __name__ == "__main__":
  main()
