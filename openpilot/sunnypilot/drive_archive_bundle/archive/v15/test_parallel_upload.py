"""Deterministic concurrency and interruption tests without contacting YouTube."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import requests

import parallel_upload as parallel
import recovery
from store import Store

CHUNK = 1024
PAYLOADS = [b"a"*1300,b"b"*1400,b"c"*227]
VIDEO = {"id":"testvideo01","status":{"privacyStatus":"private"}}


class Response:
    def __init__(self, status, offset=0, video=None):
        self.status_code=status
        self.headers={"Range":f"bytes=0-{offset-1}"} if offset else {}
        self.video=video

    def __enter__(self):
        return self

    def __exit__(self,*_):
        pass

    def json(self):
        return self.video


class FakeYouTube:
    def __init__(self, next_render, interrupt=False, lose_final=False):
        self.next_render=next_render
        self.interrupt=interrupt
        self.lose_final=lose_final
        self.received=bytearray()
        self.completed=False
        self.first_send=True

    def put(self,url,headers,data,**kwargs):
        content=headers["Content-Range"]
        if content.startswith("bytes */"):
            return Response(200,video=VIDEO) if self.completed else Response(308,len(self.received))
        if self.first_send:
            self.first_send=False
            # This can only succeed if the next render actually starts before
            # the first previous-segment upload acknowledgement.
            assert self.next_render.wait(5), "Renderer did not overlap the upload"
        start=int(content.split()[1].split("-")[0])
        assert start==len(self.received)
        self.received.extend(data)
        if self.interrupt:
            self.interrupt=False
            raise requests.ConnectionError("Lost acknowledgement after accepting bytes")
        if content.endswith("/*"):
            return Response(308,len(self.received))
        self.completed=True
        if self.lose_final:
            self.lose_final=False
            raise requests.ConnectionError("Lost final response")
        return Response(200,video=VIDEO)


class ParallelUploadTest(unittest.TestCase):
    def setup_case(self,root):
        self.store=Store(root)
        self.directory=root/"checkpoint"
        self.calls=[]
        self.reports=[]
        self.next_render=Event()
        def encode(data,index,host,directory,report):
            self.calls.append(index)
            report("rendering", "Encoded 400 of 1,200 frames", frames=400, total_frames=1200)
            if index==1:
                self.next_render.set()
            path=directory/"combined.part"
            path.write_bytes(PAYLOADS[index])
            return path,1,0
        def assemble(path,previous,frames,packets):
            return path.read_bytes(),{"sequence":previous.get("sequence",0)+1}
        stack=ExitStack()
        stack.enter_context(patch.object(parallel,"CHUNK_SIZE",CHUNK))
        stack.enter_context(patch.object(recovery,"CHUNK_SIZE",CHUNK))
        stack.enter_context(patch.object(parallel,"prepare_job",return_value={"segments":[{"first_frame":0},{"first_frame":1200},{"first_frame":2400}],
                                                                           "frames":range(3600)}))
        stack.enter_context(patch.object(parallel,"encode_checkpoint",side_effect=encode))
        stack.enter_context(patch.object(parallel,"assemble",side_effect=assemble))
        stack.enter_context(patch.object(parallel,"upload_metadata",return_value={}))
        stack.enter_context(patch.object(parallel,"open_session",return_value="mock"))
        return stack

    def run_upload(self,client):
        return parallel.recover_upload(client,{},{},"local",self.directory,"test",
                                       lambda *args,**kwargs:self.reports.append(kwargs),lambda:False,self.store,"job")

    def test_overlapping_render_and_upload(self):
        with TemporaryDirectory() as temp:
            with self.setup_case(Path(temp)):
                client=FakeYouTube(self.next_render)
                self.assertEqual(self.run_upload(client),VIDEO)
                self.assertEqual(client.received,b"".join(PAYLOADS))
                self.assertEqual(self.calls,[0,1,2])
                progress = [r for r in self.reports if r.get("segment_frames") == 400]
                self.assertEqual([r["frames"] for r in progress], [400,1600,2800])
                self.assertTrue(all(r["total_frames"] == 3600 for r in progress))
                self.assertEqual(max(r.get("frames",0) for r in self.reports),3600)
                checkpoint=self.store.checkpoint("job")
                self.assertEqual(checkpoint["ack"],sum(map(len,PAYLOADS)))
                self.assertEqual(checkpoint["index"],3)
                self.assertEqual(list(self.directory.glob("stage-*")),[])

    def test_interrupted_upload_reuses_durable_next_render(self):
        with TemporaryDirectory() as temp:
            with self.setup_case(Path(temp)):
                client=FakeYouTube(self.next_render,interrupt=True)
                with self.assertRaises(requests.ConnectionError):
                    self.run_upload(client)
                self.assertEqual(self.calls,[0,1])
                checkpoint=self.store.checkpoint("job")
                self.assertEqual(checkpoint["index"],1)
                self.assertEqual(checkpoint["ack"],0)
                self.assertTrue((self.directory/"stage-1.json").is_file())
                # Re-open checkpoint state and reconcile the accepted bytes.
                self.store=Store(Path(temp))
                self.assertEqual(self.run_upload(client),VIDEO)
                self.assertEqual(self.calls,[0,1,2])
                self.assertEqual(client.received,b"".join(PAYLOADS))

    def test_lost_final_response_reconciles_without_reencoding(self):
        with TemporaryDirectory() as temp:
            with self.setup_case(Path(temp)):
                client=FakeYouTube(self.next_render,lose_final=True)
                with self.assertRaises(requests.ConnectionError):
                    self.run_upload(client)
                self.assertEqual(self.calls,[0,1,2])
                self.assertEqual(self.run_upload(client),VIDEO)
                self.assertEqual(self.calls,[0,1,2])
                self.assertEqual(client.received,b"".join(PAYLOADS))

    def test_invalid_staged_payload_is_regenerated_before_upload(self):
        with TemporaryDirectory() as temp:
            with self.setup_case(Path(temp)):
                client=FakeYouTube(self.next_render,interrupt=True)
                with self.assertRaises(requests.ConnectionError):
                    self.run_upload(client)
                (self.directory/"stage-1.bin").write_bytes(b"x"*len(PAYLOADS[1]))
                self.assertEqual(self.run_upload(client),VIDEO)
                self.assertEqual(self.calls,[0,1,1,2])
                self.assertEqual(client.received,b"".join(PAYLOADS))


if __name__=="__main__":
    unittest.main()
