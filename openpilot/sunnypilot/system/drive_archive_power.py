"""Identify the 3X's 5 V input for offroad services."""

from openpilot.common.hardware import HARDWARE


def on_bench_power():
  try:
    voltage_mv = HARDWARE.get_voltage()
  except (OSError, ValueError, NotImplementedError):
    return False
  return 4500 <= voltage_mv <= 5500


def offroad_service_available(params, sm):
  if not params.get_bool("IsOffroad") or not sm.all_checks(["deviceState", "pandaStates"]):
    return False
  device = sm["deviceState"]
  return (not device.started and not any(p.ignitionLine or p.ignitionCan for p in sm["pandaStates"])
          and str(device.networkType) == "wifi" and not device.networkMetered and on_bench_power())
