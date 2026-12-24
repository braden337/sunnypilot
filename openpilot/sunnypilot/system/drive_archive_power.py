"""Identify the 3X's 5 V input for offroad archive operation."""

from openpilot.common.hardware import HARDWARE


def on_bench_power():
  try:
    voltage_mv = HARDWARE.get_voltage()
  except (OSError, ValueError, NotImplementedError):
    return False
  return 4500 <= voltage_mv <= 5500
