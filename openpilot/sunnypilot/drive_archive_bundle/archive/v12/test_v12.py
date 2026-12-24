"""Focused local diagnostics for grouped trips and SQLite recovery."""
import tempfile
import unittest
from pathlib import Path

import requests

from server import archive_candidates, UploadJobs
from store import Store
from trips import group_trips, home_config, uploadable_trip, full_trip_title, trip_title
from cruise import choose_areas, path_inside_home
from video_metadata import chapter_lines
from recovery import Checkpoints, CHUNK_SIZE
from threading import Lock
from legacy import forget_v11
from fragments import save_json
import fcntl


def point(lat, lon):
    return {"lat": lat, "lon": lon}


def leg(number, a, b, start_name, end_name, epoch):
    return {"id": f"route-{number}", "number": str(number), "state": "complete",
            "duration_seconds": 120, "start": {"epoch":epoch,"date":"2026-12-18","time":"12:00","zone":"America/Winnipeg"},
            "end": {"epoch":epoch+120,"date":"2026-12-18","time":"12:02","zone":"America/Winnipeg"},
            "start_fix":a, "end_fix":b, "start_location":{"name":start_name,"region":"Winnipeg"},
            "end_location":{"name":end_name,"region":"Winnipeg"}, "segment_count":2,
            "ranges":[[0,1]], "video_bytes":10, "missing_files":{"qcamera.ts":0}}


class TripsTest(unittest.TestCase):
    def setUp(self):
        self.home = point(49.95,-97.09)
        self.shop_a = point(49.96,-97.10)
        self.shop_b = point(49.9608,-97.10)
        self.places = [dict(self.home,id="h",name="Apartment",radius=250,is_home=True),
                       dict(self.shop_a,id="a",name="ING",radius=50,is_home=False),
                       dict(self.shop_b,id="b",name="88 Mart",radius=50,is_home=False)]
        self.config = home_config({"join_radius":"200"},self.places)

    def test_group_without_time_limit_and_distinct_nearby_stores(self):
        legs = [leg(1,self.home,self.shop_a,"Rivergrove","Pembina Strip",100),
                leg(2,self.shop_a,self.shop_b,"Pembina Strip","Pembina Strip",100000),
                leg(3,self.shop_b,self.home,"Pembina Strip","Rivergrove",300000),
                leg(4,self.home,self.shop_a,"Rivergrove","Pembina Strip",400000)]
        trips = group_trips(legs,self.config,self.places)
        self.assertEqual(trips[1]["title"],"ING + 88 Mart")
        self.assertEqual(trips[1]["leg_count"],3)
        self.assertEqual(trips[0]["state"],"open")
        self.assertFalse(uploadable_trip(trips[0]))
        self.assertEqual(archive_candidates(trips,[],"channel"),[trips[1]])
        self.assertEqual(archive_candidates(trips,[{"channel":{"id":"channel"},"source":{"leg_ids":["route-2"]}}],"channel"),[])

    def test_cruise_and_required_home(self):
        legs = [leg(1,self.home,self.home,"Rivergrove","Rivergrove",100)]
        self.assertEqual(group_trips(legs,None),[])
        pending=group_trips(legs,self.config,self.places)[0]
        self.assertTrue(pending["cruise_pending"])
        self.assertFalse(uploadable_trip(pending))
        legs[0]["cruise_path"]=[]
        self.assertEqual(group_trips(legs,self.config,self.places)[0]["title"],"Cruise")

    def test_cruise_areas_farthest_and_chronological_order(self):
        def fix(lat, name, tick):
            return {"lat":lat,"lon":self.home["lon"],"timestamp":tick*5000,
                    "area":{"name":name,"region":"Winnipeg"}}
        path=[fix(49.95,"Rivergrove",0),fix(49.953,"A",1),fix(49.954,"A",2),
              fix(49.955,"B",3),fix(49.956,"B",4),fix(49.957,"B",5),
              fix(49.958,"C",6),fix(49.959,"C",7),fix(49.960,"D",8)]
        areas=choose_areas(path,self.config,[{"name":"Rivergrove","region":"Winnipeg"}])
        self.assertEqual(len(areas),3)
        self.assertEqual(areas[-1],"D")
        self.assertNotIn("Rivergrove",areas)
        self.assertEqual(trip_title([],True,"Cruise",["A","B","D"]),"Cruise via A + B + D")

    def test_home_only_exclusion_includes_movement_inside_radius(self):
        a = leg(1,self.home,self.home,"Rivergrove","Rivergrove",100)
        a["cruise_path"] = [dict(self.home, timestamp=i*5000,
                                 lat=self.home["lat"] + (.001 if i%2 else 0)) for i in range(25)]
        trips = group_trips([a],self.config,self.places)
        self.assertEqual(trips,[])
        self.assertEqual(archive_candidates(trips,[],"channel"),[])
        a["cruise_path"][12]["lat"] += .01
        trip = group_trips([a],self.config,self.places)[0]
        self.assertEqual(trip["state"],"complete")
        self.assertTrue(uploadable_trip(trip))
        self.assertFalse(path_inside_home(a["cruise_path"][:2],self.config,120))

    def test_trip_chapters_use_encoded_leg_positions(self):
        legs = [leg(1,self.home,self.shop_a,"Rivergrove","Pembina Strip",100),
                leg(2,self.shop_a,self.shop_b,"Pembina Strip","Pembina Strip",100000),
                leg(3,self.shop_b,self.home,"Pembina Strip","Rivergrove",300000)]
        trip = group_trips(legs,self.config,self.places)[0]
        data = {"frames": [None]*7200, "segments": [
            {"route":"route-1","first_frame":0},
            {"route":"route-2","first_frame":2400},
            {"route":"route-3","first_frame":4800}]}
        self.assertEqual(chapter_lines(trip,data),["00:00 ING","02:00 88 Mart","04:00 Home"])

    def test_cruise_chapters_use_retained_frames(self):
        route = {"cruise":True,"cruise_area_entries":[
            {"name":"A","timestamp":1000},{"name":"B","timestamp":41000},
            {"name":"C","timestamp":71000}]}
        frames = [[i*50000000 + (10000000000 if i >= 600 else 0)] for i in range(1800)]
        self.assertEqual(chapter_lines(route,{"frames":frames}),["00:00 A","00:31 B","01:01 C"])

    def test_long_trip_preserves_entire_stop_list(self):
        stops=["Store "+str(i)*10 for i in range(12)]
        self.assertLessEqual(len(trip_title(stops)),100)
        self.assertEqual(full_trip_title(stops)," + ".join(stops))


class Response:
    def __init__(self,status,offset=0,video=None):
        self.status_code=status
        self.headers={"Range":f"bytes=0-{offset-1}"} if offset else {}
        self.video=video
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def json(self):return self.video


class SimulatedUpload:
    def __init__(self):
        self.received=bytearray()
        self.interrupt=True
    def put(self,url,headers,data,**kwargs):
        content=headers["Content-Range"]
        if content.startswith("bytes */"):
            return Response(308,len(self.received))
        offset=int(content.split()[1].split("-")[0])
        assert offset==len(self.received)
        self.received.extend(data)
        if self.interrupt:
            self.interrupt=False
            raise requests.ConnectionError("Disconnected after accepting bytes")
        if content.endswith("/*"):
            return Response(308,len(self.received))
        return Response(200,video={"id":"testvideo01","status":{"privacyStatus":"private"}})


class CheckpointTest(unittest.TestCase):
    def test_sqlite_recover_after_lost_acknowledgement(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            store=Store(root)
            directory=root/"buffer"
            cp=Checkpoints(directory,store,"job")
            cp.commit(session="mock")
            first=b"x"*(CHUNK_SIZE+128)
            second=b"y"*1024
            cp.append(first,{},False)
            store.save_manifest("job",{"segments":[1,2]})
            client=SimulatedUpload()
            with self.assertRaises(requests.ConnectionError):
                cp.send(client)
            recovered=Checkpoints(directory,Store(root),"job")
            self.assertEqual(recovered.state["ack"],0)
            recovered.reconcile(client)
            self.assertEqual(recovered.state["ack"],CHUNK_SIZE)
            recovered.compact()
            recovered.append(second,{},True)
            video=recovered.send(client)
            self.assertEqual(video["id"],"testvideo01")
            self.assertEqual(client.received,first+second)
            self.assertEqual(store.manifest("job")["segments"],[1,2])
            self.assertEqual(Store(root).checkpoint("job")["video"]["id"],"testvideo01")


class ForgetTest(unittest.TestCase):
    def test_selective_sqlite_forget_and_late_worker_update(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);store=Store(root)
            class App:
                lock=Lock()
                settings={"auto_archive":True}
                def snapshot(self):return {}
            manager=UploadJobs(App(),None,root,store)
            removed={"id":"a"*32,"created":"1","route":"trip-a","state":"paused","source":{}}
            kept={"id":"b"*32,"created":"2","route":"trip-b","state":"uploaded","source":{}}
            manager.jobs=[removed,kept]
            store.save_jobs(manager.jobs)
            store.save_checkpoint(removed["id"],{"ack":123})
            directory=manager.root/removed["id"]
            directory.mkdir()
            (directory/"buffer.bin").write_bytes(b"checkpoint")
            manager.action({"job":removed["id"],"action":"forget"})
            manager.update(removed,message="Late completion message")
            self.assertEqual([job["id"] for job in Store(root).jobs()],[kept["id"]])
            self.assertIsNone(store.checkpoint(removed["id"]))
            self.assertFalse(directory.exists())
            self.assertFalse(store.get("settings")["auto_archive"])

    def test_legacy_forget_requires_stopped_server_and_keeps_other_jobs(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            removed={"id":"a"*32,"route":"route-a","state":"uploading","title":"A"}
            kept={"id":"b"*32,"route":"route-b","state":"uploaded","title":"B"}
            save_json(root/"uploads-v11.json",[removed,kept])
            save_json(root/"settings-v11.json",{"auto_archive":True})
            directory=root/"v11-checkpoints"/removed["id"]
            directory.mkdir(parents=True)
            (directory/"buffer.bin").write_bytes(b"checkpoint")
            with (root/"v11.lock").open("a") as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaises(ValueError):
                    forget_v11(root,removed["id"])
            records,backup=forget_v11(root,removed["id"])
            self.assertEqual(records,[removed])
            self.assertTrue(backup.is_file())
            self.assertFalse(directory.exists())
            import json
            self.assertEqual(json.loads((root/"uploads-v11.json").read_text()),[kept])
            self.assertFalse(json.loads((root/"settings-v11.json").read_text())["auto_archive"])


if __name__ == "__main__":
    unittest.main()
