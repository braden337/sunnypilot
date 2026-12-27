"""Exercise the openpilot 1.0 log schema with simulated frames, clocks and GPS."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest import TestCase, mock
import importlib.util
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "v12"))
from catalog_compat import CompatibleCatalog


def load_reader(name):
    spec = importlib.util.spec_from_file_location(f"v14_test_{name}", HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def event(kind, timestamp, data):
    return SimpleNamespace(which=lambda: kind, logMonoTime=timestamp, valid=True, **{kind: data})


class SchemaTest(TestCase):
    def test_openpilot_1_0_discovery_gps_and_frame_extraction(self):
        first = 10_000_000_000
        wall = 1_800_000_000_000_000_000
        names = ("narrowRoadEncodeIdx", "wideRoadEncodeIdx", "cabinEncodeIdx")
        gps = SimpleNamespace(latitude=49.9, longitude=-97.1, unixTimestampMillis=wall // 1_000_000,
                              hasFix=True, horizontalAccuracy=2, speed=10, bearingDeg=0)
        active = json.dumps({"displayName": "Test model"}).encode()
        init = SimpleNamespace(wallTimeNanos=wall, version="test", gitCommit="1234567890",
                               gitBranch="test", gitCommitDate="1800000000",
                               params=SimpleNamespace(entries=[SimpleNamespace(key="ModelManager_ActiveBundle", value=active)]))
        events = [event("initData", first, init), event("clocks", first, SimpleNamespace(wallTimeNanos=wall)),
                  event("gpsLocation", first, gps), event("sentinel", first, SimpleNamespace(type="startOfRoute"))]
        for frame in range(3):
            stamp = first + frame * 50_000_000
            for name in names:
                # Reproduce compensating EOF jitter on both road and cabin cameras.
                jitter = (10_734_000 if name == "cabinEncodeIdx" else 10_558_000) if frame == 1 else 0
                eof = stamp + jitter + (25_000_000 if name == "cabinEncodeIdx" else 0)
                events.append(event(name, eof, SimpleNamespace(
                    type="fullHEVC", segmentNum=0, segmentId=frame, frameId=frame, timestampEof=eof)))
            events.append(event("carState", stamp, SimpleNamespace(vEgo=10)))
        events.append(event("sentinel", first + 100_000_000, SimpleNamespace(type="endOfRoute")))
        log = SimpleNamespace(Event=SimpleNamespace(read_multiple_bytes=lambda raw: iter(events)))
        openpilot = ModuleType("openpilot")
        openpilot_cereal = ModuleType("openpilot.cereal")
        openpilot_cereal.log = log
        openpilot.cereal = openpilot_cereal
        zstandard = ModuleType("zstandard")
        zstandard.ZstdDecompressor = lambda: SimpleNamespace(stream_reader=lambda handle: handle)
        modules = {"cereal": None, "openpilot": openpilot,
                   "openpilot.cereal": openpilot_cereal, "zstandard": zstandard}
        with mock.patch.dict(sys.modules, modules), TemporaryDirectory() as temporary:
            root = Path(temporary)
            route = "00000000--abc"
            directory = root / f"{route}--0"
            directory.mkdir()
            for name in ("fcamera.hevc", "ecamera.hevc", "dcamera.hevc", "rlog.zst", "qlog.zst"):
                (directory / name).write_bytes(b"x")
            discovery = load_reader("device")
            discovery.BASE = root
            summary = discovery.describe(route, [0])
            self.assertEqual(summary["start"], wall)
            self.assertEqual(summary["end"], wall + 100_000_000)
            self.assertTrue(summary["start_of_route"] and summary["end_of_route"])
            self.assertEqual(summary["start_fix"]["lat"], 49.9)
            gps_reader = load_reader("cruise_path_device")
            self.assertEqual(gps_reader.fixes(directory / "rlog.zst", 1000)[0]["lat"], 49.9)
            extract = load_reader("extract")
            extract.BASE = root
            settings = {"audio": False, "speed": True, "street": True, "clock": True,
                        "per_camera_alignment": True, "fill_missing_frames": True}
            result = extract.segment(route, 0, ["fcamera", "ecamera", "dcamera"], settings, True, True)
            self.assertEqual(result["camera_counts"], [3, 3, 3])
            self.assertEqual(result["frame_count"], 3)
            self.assertEqual(result["camera_timelines"]["dcamera"]["gaps"], [])
            self.assertEqual(result["camera_timelines"]["dcamera"]["source_frame_count"], 3)
            timestamps, gaps = extract.frame_timeline([(0, first), (1, first+80_000_000),
                                                       (2, first+100_000_000)], 0, True)
            self.assertEqual(timestamps, [first, first+80_000_000, first+100_000_000])
            self.assertEqual(gaps, [])
            with self.assertRaises(ValueError):
                extract.frame_timeline([(0, first), (1, first+110_000_000)], 0, True)
            with self.assertRaises(ValueError):
                extract.frame_timeline([(0, first), (0, first+50_000_000)], 0, True)
            with self.assertRaises(ValueError):
                extract.frame_timeline([(0, first), (1, first)], 0, True)
            with self.assertRaises(ValueError):
                extract.frame_timeline([(i, first+i*50_000_000+(30_000_000 if i>=20 else 0))
                                        for i in range(40)], 0, True)
            # The clock can settle by more than half a frame over many seconds
            # while consecutive captures and the total excursion stay bounded.
            drifting = [(i, first + i*50_000_000 - round(38_000_000 * (1 - 0.995**i)))
                        for i in range(1200)]
            timestamps, gaps = extract.frame_timeline(drifting, 0, True)
            self.assertEqual(timestamps, [timestamp for _, timestamp in drifting])
            self.assertEqual(gaps, [])
            with self.assertRaisesRegex(ValueError, "sustained timing discontinuity"):
                extract.frame_timeline([(i, first+i*50_000_000+(33_000_000 if i>=27 else 0))
                                        for i in range(100)], 0, True)
            _, gaps = extract.frame_timeline([(0, first), (2, first+100_000_000)], 0, True)
            self.assertEqual(gaps, [[1, 1]])
            self.assertEqual(result["road_first"], first)
            self.assertEqual(result["readings"], [[first + i*50_000_000 + (10_558_000 if i == 1 else 0), 36] for i in range(3)])
            self.assertEqual(result["trip"]["models"], ["Test model"])
            self.assertEqual(result["gps"][0]["lat"], 49.9)

    def test_segment_join_uses_stable_clock_phase(self):
        from pipeline import continuous_frame_join
        previous = {"last_id": 99, "last_eof_ns": 4_950_000_000, "clock_phase_ns": 0}
        current = {"first_id": 100, "first_eof_ns": 5_030_000_000, "clock_phase_ns": 800_000}
        self.assertTrue(continuous_frame_join(previous, current))
        self.assertFalse(continuous_frame_join(previous, dict(current, clock_phase_ns=50_000_000)))
        self.assertFalse(continuous_frame_join(previous, dict(current, first_id=99)))
        self.assertFalse(continuous_frame_join(previous, dict(current, first_eof_ns=previous["last_eof_ns"])))
        self.assertFalse(continuous_frame_join(previous, {k:v for k,v in current.items() if k!="clock_phase_ns"}))

    def test_cached_failed_discovery_is_retried(self):
        catalog = CompatibleCatalog.__new__(CompatibleCatalog)
        healthy = {"start_mono": 1, "end_mono": 2, "start": 3, "end": 4,
                   "start_fix": {"lat": 1}, "end_fix": {"lat": 1}}
        catalog.entries = {"healthy": {"signature": "same", "recording": healthy},
                           "failed": {"signature": "same", "recording": dict(healthy, start=None)}}
        self.assertFalse(catalog.needs_description("healthy", "same"))
        self.assertTrue(catalog.needs_description("healthy", "changed"))
        self.assertTrue(catalog.needs_description("failed", "same"))
        catalog.entries["failed"]["recording"].update(reader_version=14, warnings=["read failure"])
        self.assertTrue(catalog.needs_description("failed", "same"))
        catalog.entries["failed"]["recording"].update(healthy)
        self.assertFalse(catalog.needs_description("failed", "same"))
