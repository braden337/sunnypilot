"""Openpilot 1.0 catalog reader and recovery of failed descriptions."""
from pathlib import Path

from geo_catalog import GeoCatalog

HERE = Path(__file__).resolve().parent
READER_VERSION = 14


class CompatibleCatalog(GeoCatalog):
    device_script = HERE / "device.py"
    gps_script = HERE / "cruise_path_device.py"

    def needs_description(self, route, signature):
        if super().needs_description(route, signature):
            return True
        recording = self.entries[route]["recording"]
        timing_missing = any(recording.get(key) is None for key in ("start_mono", "end_mono", "start", "end"))
        gps_missing = any(recording.get(key) is None for key in ("start_fix", "end_fix"))
        missing_span = "retained_duration" in recording and recording["retained_duration"] is None
        # Repair cached descriptions produced by readers that could not
        # recognize the new schema, without rescanning valid old recordings.
        if recording.get("reader_version") != READER_VERSION:
            return timing_missing or gps_missing or missing_span
        return bool(recording.get("warnings")) and (timing_missing or gps_missing or missing_span)

    def remote(self, mode, payload=None):
        result = super().remote(mode, payload)
        if mode == "describe":
            for recording in result.values():
                recording["reader_version"] = READER_VERSION
        return result
